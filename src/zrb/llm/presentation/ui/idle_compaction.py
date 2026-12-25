"""The compaction a quiet chat runs, the way every UI runs it.

A chat that sits quiet near its compaction trigger is compacted before the
provider's prefix cache lapses (`LLM_IDLE_COMPACTION_DELAY_MINUTES`): the
summary forks the turn's last request at cache price, and the next turn opens
on the compacted history instead of re-reading the whole one cold. The queue
decides *when* (`MessageQueue.get_ready_or_idle`); this module is the job it
queues, written once for `BaseUI` and `MultiUI` as `turn_execution` is.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from typing import TYPE_CHECKING

from zrb.config.config import CFG
from zrb.context.any_context import current_ctx
from zrb.llm.capabilities.hook.contracts.types import HookEvent
from zrb.llm.contracts.shared.agent_state import (
    current_model,
    current_small_model,
    override_run_scope,
)
from zrb.llm.engine.summarizer import compact_idle_history
from zrb.llm.presentation.ui.base.message_queue import QueuedMessage
from zrb.llm.presentation.ui.turn_execution import create_turn_session
from zrb.llm.presentation.ui.turn_hooks import get_turn_hook_manager
from zrb.util.cli.style import stylize_muted
from zrb.util.contextvar_scope import scoped

if TYPE_CHECKING:
    from zrb.llm.capabilities.history_manager.any_history_manager import (
        AnyHistoryManager,
    )
    from zrb.llm.orchestration.task.llm_task import LLMTask
    from zrb.llm.presentation.ui.turn_execution import TurnHost


def create_idle_compaction_job(ui: "TurnHost") -> QueuedMessage:
    """The queue entry that compacts *ui*'s conversation once it has gone quiet.

    Queued like any job, so it never overlaps a turn: a message typed while it
    runs waits behind it, and Esc cancels it as it cancels a turn, leaving the
    history as it was.
    """
    return QueuedMessage(
        text="",
        attachments=[],
        kind="compact",
        run=lambda: run_idle_compaction(ui, ui.llm_task),
    )


async def run_idle_compaction(ui: "TurnHost", llm_task: "LLMTask | None") -> None:
    """Compact *ui*'s conversation when it is near its trigger, and say so.

    Prints through a session bound to *ui*, as a turn does, so the
    summarizer's own lines land in the transcript rather than on a stderr the
    terminal UI is drawing over. Nothing is printed for a history below the
    gate.
    """
    if llm_task is None:
        return
    # The quiet spell is an event of its own, before the compaction: a hook that
    # holds work for later (the memory reviewer's waiting turns) takes it now,
    # and runs in the background, so the compaction below is not held for it.
    await get_turn_hook_manager(llm_task).execute_hooks(
        HookEvent.IDLE, {"quiet_minutes": CFG.LLM_IDLE_COMPACTION_DELAY_MINUTES}
    )
    session = create_turn_session(ui, "", [])
    ctx = session.get_ctx(llm_task)
    ui.set_thinking(True)
    try:
        with scoped(current_ctx, ctx):
            reply = await compact_conversation(
                ui,
                llm_task.get_history_manager(ctx),
                llm_task.get_conversation_name(ctx),
            )
        if reply:
            ui.append_to_output(stylize_muted(f"\n  {reply}\n"))
    finally:
        ui.set_thinking(False, repaint=False)
        await ui.session.update_system_info()
        ui.display.invalidate_ui()


async def compact_conversation(
    ui: "TurnHost", history_manager: "AnyHistoryManager", conversation_name: str
) -> str:
    """Compact the stored conversation if it is past the idle gate.

    The idle counterpart of `/compress`: the same load, model scope and save,
    but `compact_idle_history` decides whether the history is large enough to
    be worth it and hands it back unchanged when it is not. Answers the line
    to show, or `""` when nothing changed.
    """
    history = await asyncio.to_thread(history_manager.load, conversation_name)
    if not history:
        return ""
    with _conversation_model_scope(ui):
        compacted = await compact_idle_history(
            history,
            session_name=conversation_name,
            history_dir=history_manager.storage_dir,
        )
    if compacted == history:
        return ""
    history_manager.update(conversation_name, compacted)
    await asyncio.to_thread(history_manager.save, conversation_name)
    ui.session.reset_context_usage()
    return "Conversation history compressed while the chat was quiet."


@contextmanager
def _conversation_model_scope(ui: "TurnHost") -> Iterator[None]:
    """Bind *ui*'s `/model` and `/model small`, as a run binds them.

    No run is open while the chat is quiet, and the summarizer resolves the
    conversation's model from these: unbound, it would fall back to `CFG` and
    write the summary on a model whose cache holds nothing of this chat. Only a
    choice the session made is bound, as `session_model_scope` does for
    `/compress`.
    """
    session = ui.session
    with ExitStack() as stack:
        if session.small_model is not None:
            stack.enter_context(scoped(current_small_model, session.small_model))
            stack.enter_context(override_run_scope(small_model=session.small_model))
        if session.model is not None:
            stack.enter_context(scoped(current_model, session.model))
            stack.enter_context(override_run_scope(model=session.model))
        yield
