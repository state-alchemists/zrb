"""Per-session chat loop: drains the SSE input queue, drives `LLMChatTask`.

All SSE sessions share one `LLMChatTask`. A message runs with its
conversation's history store, UI, approval channel and hook manager bound as a
`ConversationWiring`, which the task's run reads before its own fields, so the
shared task is never changed and put back per message. Messages still run one
at a time, under `ChatSessionManager.task_lock` (see `_run_one_message`).
"""

from __future__ import annotations

import asyncio
import time
import traceback
from typing import TYPE_CHECKING

from zrb.config.config import CFG
from zrb.context.shared_context import SharedContext
from zrb.llm.contracts.shared.ambient_state import (
    current_chat_session_id,
    input_provenance,
)
from zrb.llm.orchestration.task.chat.conversation_wiring import (
    ConversationWiring,
    conversation_wiring_scope,
    create_conversation_hook_manager,
)
from zrb.runner.chat.chat_session import ChatSession, QueuedMessage
from zrb.runner.chat.chat_session_manager import ChatSessionManager
from zrb.runner.chat.chat_session_quiet import (
    fire_session_idle,
    is_session_quiet,
    mark_turn_finished,
)
from zrb.runner.chat.http_ui import create_http_ui_factory
from zrb.session.session import Session
from zrb.util.contextvar_scope import scoped
from zrb.util.exception import exception_summary

if TYPE_CHECKING:
    from collections.abc import Callable

    from zrb.llm.orchestration.task.chat.task import LLMChatTask
    from zrb.llm.presentation.ui.any_ui import AnyUI
    from zrb.runner.chat.http_chat import HTTPChatApprovalChannel


async def run_chat_session(
    session: ChatSession,
    llm_chat_task: "LLMChatTask",
    session_manager: ChatSessionManager,
) -> None:
    """Drive an SSE chat session through `llm_chat_task` until cancelled."""
    current_task = asyncio.current_task()
    if current_task is None:
        raise RuntimeError(
            "a chat session must be driven from inside a task it can be cancelled by"
        )

    approval_channel = session.approval_channel
    # The route hands a channel in before it starts the session: without one
    # there is nobody to answer the tool calls this session will make.
    if approval_channel is None:
        raise RuntimeError(
            "a chat session needs an approval channel; the route hands one in "
            "before it starts the session"
        )
    http_ui_factory = create_http_ui_factory(
        session_manager,
        session.session_id,
        session.session_name,
        approval_channel,
    )

    try:
        session_manager.set_processing(session.session_id, False)
        while True:
            queued = await _next_queued_message(session, current_task)
            if queued is None:
                if is_session_quiet(session, time.monotonic()):
                    await fire_session_idle(session)
                continue

            await _process_queued_message(
                session,
                queued,
                llm_chat_task,
                session_manager,
                http_ui_factory,
                approval_channel,
            )
    except asyncio.CancelledError:
        raise
    except Exception as e:
        error_msg = f"[ERROR] {str(e)}\n{traceback.format_exc()}\n"
        await session_manager.broadcast(session.session_id, error_msg)
    finally:
        session_manager.set_processing(session.session_id, False)


async def _process_queued_message(
    session: ChatSession,
    queued: QueuedMessage,
    llm_chat_task: "LLMChatTask",
    session_manager: ChatSessionManager,
    http_ui_factory: "Callable[..., AnyUI]",
    approval_channel: "HTTPChatApprovalChannel",
) -> None:
    message = queued["message"]
    session_manager.set_processing(session.session_id, True)
    CFG.LOGGER.info(f"Processing message: {message[:100]}")
    await session_manager.broadcast(session.session_id, f"[USER] {message}")
    session_obj = Session(
        shared_ctx=_create_message_context(
            session.session_name, message, queued.get("attachments") or []
        )
    )
    try:
        with scoped(input_provenance, queued.get("source")):
            await _run_one_message(
                session,
                session_obj,
                llm_chat_task,
                session_manager,
                http_ui_factory,
                approval_channel,
            )
    except asyncio.CancelledError:
        session_manager.set_processing(session.session_id, False)
        raise
    except Exception as e:
        # Already broadcast; keep the loop alive for queued messages.
        CFG.LOGGER.error(f"LLM task error: {exception_summary(e)}")
    session_manager.set_processing(session.session_id, False)
    mark_turn_finished(session, time.monotonic())


async def _next_queued_message(
    session: ChatSession, current_task: "asyncio.Task"
) -> "QueuedMessage | None":
    """The next queued message, or `None` when the poll timed out."""
    try:
        return await asyncio.wait_for(
            session.input_queue.get(),
            timeout=CFG.LLM_INPUT_QUEUE_TIMEOUT / 1000,
        )
    except asyncio.TimeoutError:
        if current_task.cancelling() > 0:
            # wait_for's timeout raced an external cancel() and swallowed it.
            raise asyncio.CancelledError()
        return None


def _create_message_context(
    session_name: str, message: str, attachments: list[str]
) -> SharedContext:
    """The `SharedContext` one queued message runs under."""
    return SharedContext(
        input={
            "message": message,
            "session": session_name,
            "yolo": "false",
            # Comma-joined, matching the CLI's `--attach` input.
            "attach": ",".join(attachments),
            "model": "",
            # Otherwise the CLI default (True in a terminal) runs the
            # interactive branch per message: history replay, SESSION_END hooks.
            "interactive": "false",
        }
    )


async def _run_one_message(
    session: ChatSession,
    session_obj: Session,
    llm_chat_task: "LLMChatTask",
    session_manager: ChatSessionManager,
    http_ui_factory: "Callable[..., AnyUI]",
    approval_channel: "HTTPChatApprovalChannel",
) -> None:
    """Run one message through the shared task, wired to this conversation."""
    wiring = _create_conversation_wiring(
        session, llm_chat_task, session_manager, http_ui_factory, approval_channel
    )
    llm_task: asyncio.Task | None = None
    # Nothing on the task is swapped any more, but a run still writes to it (the
    # prompt manager's model is set per run), so messages stay one at a time.
    async with session_manager.task_lock:
        try:
            # create_task copies the context, so the run keeps both bindings.
            with (
                scoped(current_chat_session_id, session.session_id),
                conversation_wiring_scope(wiring),
            ):
                llm_task = asyncio.create_task(
                    _run_llm_message(
                        session_obj,
                        CFG.LLM_REQUEST_TIMEOUT / 1000,
                        llm_chat_task,
                        session_manager,
                        session.session_id,
                    )
                )
            await llm_task
            CFG.LOGGER.info("LLM task completed")
        except asyncio.CancelledError:
            await _unwind_cancelled_task(llm_task)
            raise
        finally:
            session.chat_ui = None


def _create_conversation_wiring(
    session: ChatSession,
    llm_chat_task: "LLMChatTask",
    session_manager: ChatSessionManager,
    http_ui_factory: "Callable[..., AnyUI]",
    approval_channel: "HTTPChatApprovalChannel",
) -> ConversationWiring:
    """What this conversation's message runs through.

    The hook manager is the conversation's own, made with its first message and
    kept across the rest, so a hook's state (the memory reviewer's waiting turns)
    outlives one message and `Idle` and `SessionEnd` reach it. A task built with
    a `hook_manager` lends that one to every conversation instead.
    """
    if session.hook_manager is None:
        configured = llm_chat_task.hook_manager
        if configured is None:
            session.hook_manager = create_conversation_hook_manager(llm_chat_task)
        else:
            # A manager the task was built with is the one its hooks are on, so
            # every conversation of the task uses it rather than a fresh one.
            session_manager.share_hook_manager(configured, llm_chat_task.hook_factories)
            session.hook_manager = configured
            session.owns_hook_manager = False
    return ConversationWiring(
        history_manager=session_manager.history_manager,
        ui_factories=(http_ui_factory,),
        approval_channels=(approval_channel,),
        hook_manager=session.hook_manager,
        owns_hook_manager=session.owns_hook_manager,
    )


async def _unwind_cancelled_task(llm_task: "asyncio.Task | None") -> None:
    """Cancel an in-flight run and wait for it to unwind before config is restored."""
    if llm_task is None or llm_task.done():
        return
    llm_task.cancel()
    try:
        await llm_task
    except asyncio.CancelledError:
        pass
    except Exception as unwind_error:
        CFG.LOGGER.warning(f"LLM task error during cancel-unwind: {unwind_error!r}")


async def _run_llm_message(
    session_obj: Session,
    timeout: float,
    llm_chat_task: "LLMChatTask",
    session_manager: ChatSessionManager,
    session_id: str,
) -> None:
    """Run one message through the chat task; broadcast failures, then re-raise."""
    try:
        async with asyncio.timeout(timeout):
            await llm_chat_task.async_run(session=session_obj)
    except asyncio.CancelledError:
        raise
    except asyncio.TimeoutError:
        await session_manager.broadcast(session_id, "[TIMEOUT] LLM request timed out")
        raise
    except Exception:
        error_details = traceback.format_exc()
        await session_manager.broadcast(session_id, f"[ERROR] {error_details}")
        raise
