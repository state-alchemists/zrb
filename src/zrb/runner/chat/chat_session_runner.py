"""Per-session chat loop: drains the SSE input queue, drives `LLMChatTask`.

All SSE sessions share one `LLMChatTask`. Per message, under
`ChatSessionManager.task_lock`, the task's UI/approval/history config is
pointed at this session, the message runs, and the prior config is restored.
"""

from __future__ import annotations

import asyncio
import time
import traceback
from typing import TYPE_CHECKING, TypedDict

from zrb.config.config import CFG
from zrb.context.shared_context import SharedContext
from zrb.llm.contracts.shared.ambient_state import (
    current_chat_session_id,
    input_provenance,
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

    from zrb.llm.capabilities.approval.any_approval_channel import AnyApprovalChannel
    from zrb.llm.capabilities.history_manager.any_history_manager import (
        AnyHistoryManager,
    )
    from zrb.llm.capabilities.hook.manager import HookManager
    from zrb.llm.orchestration.task.chat.task import LLMChatTask
    from zrb.llm.presentation.ui.any_ui import AnyUI
    from zrb.runner.chat.http_chat import HTTPChatApprovalChannel


class TaskConfigSnapshot(TypedDict):
    """The shared task's mutable wiring, captured so one message cannot leak
    its session's UI, approvals or history into the next."""

    ui_factories: "list[Callable[..., AnyUI]]"
    approval_channels: "list[AnyApprovalChannel]"
    history_manager: "AnyHistoryManager | None"
    include_default_ui: bool
    hook_manager: "HookManager | None"
    active_hook_manager: "HookManager | None"
    hook_factories: "list[Callable[[HookManager], None]]"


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
    """Configure the shared task for this session, run one message, restore it."""
    llm_task: asyncio.Task | None = None
    async with session_manager.task_lock:
        saved = _snapshot_task_config(llm_chat_task)
        _apply_session_config(
            llm_chat_task,
            history_manager=session_manager.history_manager,
            ui_factory=http_ui_factory,
            approval_channel=approval_channel,
            hook_manager=session.hook_manager,
        )
        try:
            # create_task copies the context, so the run keeps this value.
            with scoped(current_chat_session_id, session.session_id):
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
            _adopt_hook_manager(session, llm_chat_task)
            _apply_task_config(llm_chat_task, saved)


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


def _snapshot_task_config(llm_chat_task: "LLMChatTask") -> TaskConfigSnapshot:
    """Capture the shared task's mutable wiring so it can be restored after a run."""
    return {
        "ui_factories": list(llm_chat_task.ui_factories),
        "approval_channels": list(llm_chat_task.approval_channels),
        "history_manager": llm_chat_task.history_manager,
        "include_default_ui": llm_chat_task.include_default_ui,
        "hook_manager": llm_chat_task.hook_manager,
        "active_hook_manager": llm_chat_task.active_hook_manager,
        "hook_factories": list(llm_chat_task.hook_factories),
    }


def _apply_session_config(
    llm_chat_task: "LLMChatTask",
    history_manager: "AnyHistoryManager",
    ui_factory: "Callable[..., AnyUI]",
    approval_channel: "HTTPChatApprovalChannel",
    hook_manager: "HookManager | None",
) -> None:
    """Point the shared task at this session's UI factory / approval channel / history / hooks.

    The hook manager is the conversation's own, so a hook's state outlives one
    message. A message that has it runs no hook factory again: they registered on
    it during the conversation's first message, and a second run would register
    them twice. Until then `active_hook_manager` is cleared, so what the run
    creates is what `_adopt_hook_manager` finds, never another session's.
    """
    llm_chat_task.history_manager = history_manager
    llm_chat_task.ui_factories = [ui_factory]
    llm_chat_task.approval_channels = [approval_channel]
    llm_chat_task.include_default_ui = False
    llm_chat_task.hook_manager = hook_manager
    llm_chat_task.active_hook_manager = None
    if hook_manager is not None:
        llm_chat_task.set_hook_factories([])


def _adopt_hook_manager(session: ChatSession, llm_chat_task: "LLMChatTask") -> None:
    """Keep the manager the session's first message built for its later ones."""
    if session.hook_manager is None:
        session.hook_manager = llm_chat_task.active_hook_manager


def _apply_task_config(
    llm_chat_task: "LLMChatTask", config: TaskConfigSnapshot
) -> None:
    """Restore a snapshot produced by `_snapshot_task_config`."""
    llm_chat_task.ui_factories = config["ui_factories"]
    llm_chat_task.approval_channels = config["approval_channels"]
    llm_chat_task.history_manager = config["history_manager"]
    llm_chat_task.include_default_ui = config["include_default_ui"]
    llm_chat_task.hook_manager = config["hook_manager"]
    llm_chat_task.active_hook_manager = config["active_hook_manager"]
    llm_chat_task.set_hook_factories(config["hook_factories"])
