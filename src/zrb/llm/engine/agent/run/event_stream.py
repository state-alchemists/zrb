"""The event stream handler of one `agent.run()` call, and what it publishes."""

from __future__ import annotations

from typing import TYPE_CHECKING

from zrb.llm.contracts.shared.shell_cut import get_run_shell_cut_signal
from zrb.llm.engine.agent.run.checkpoint_writer import CheckpointWriter
from zrb.llm.engine.agent.run.partial_run import PartialRunAccumulator
from zrb.llm.engine.agent.run.turn_output import restore_unflattened_history

if TYPE_CHECKING:
    from collections.abc import AsyncIterable

    from pydantic_ai import RunContext
    from pydantic_ai.agent import EventStreamHandler

    from zrb.llm.engine.agent.run.typing_aliases import (
        History,
        StreamEventHandler,
        UIEvent,
    )
    from zrb.llm.presentation.ui.any_ui import AnyUI


def create_event_stream_handler(
    effective_ui: AnyUI | None,
    effective_event_handler: StreamEventHandler | None,
    partial_run: PartialRunAccumulator,
    checkpoint_writer: CheckpointWriter | None = None,
    baseline_len: int = 0,
    unflatten_prefix: tuple[History, int] | None = None,
) -> "EventStreamHandler[None]":
    """Build the `event_stream_handler` for one `agent.run()` call.

    Registers the live `RunContext` on the UI so a mid-turn message can be
    steered into this run; the caller clears it after `agent.run()`.
    `checkpoint_writer` is offered a snapshot whenever `ctx.messages` grows and
    ends in a `ModelRequest` — a structurally complete history.
    """
    last_checkpoint_len = baseline_len

    async def _handler(
        ctx: "RunContext[None]", events: AsyncIterable["UIEvent"]
    ) -> None:
        nonlocal last_checkpoint_len
        set_active_run_context(effective_ui, ctx)
        async for event in events:
            partial_run.record_event(event)
            # Live reference for the crash/cancel fallback in `_execution_loop`.
            partial_run.set_live_history(ctx.messages, unflatten_prefix)
            if effective_event_handler:
                await effective_event_handler(event)
            if _is_checkpoint_boundary(ctx.messages, last_checkpoint_len):
                last_checkpoint_len = len(ctx.messages)
                # A structurally complete history: the moment a message held in
                # the queue can join this turn and be read by its next request
                # (ADR-0076).
                deliver_queued_messages(effective_ui)
                if checkpoint_writer is not None:
                    # Copy now: the source list keeps growing.
                    checkpoint_writer.submit(
                        list(
                            restore_unflattened_history(ctx.messages, unflatten_prefix)
                        )
                    )

    return _handler


def set_active_run_context(
    effective_ui: AnyUI | None, ctx: "RunContext[None] | None"
) -> None:
    """Best-effort: not every `AnyUI` implementer supports steering.

    The run's cut signal is published beside it, and both are read through the
    same UI the keybinding handler already has — the handler runs in the UI's
    task, where the run's context variables are not visible.
    """
    if effective_ui is None:
        return
    signal = get_run_shell_cut_signal() if ctx is not None else None
    for name, value in (("active_run_context", ctx), ("shell_cut_signal", signal)):
        try:
            setattr(effective_ui, name, value)
        except AttributeError:
            pass


def _is_checkpoint_boundary(messages: History, last_checkpoint_len: int) -> bool:
    # lazy: heavy third-party
    from pydantic_ai.messages import ModelRequest

    return len(messages) > last_checkpoint_len and isinstance(
        messages[-1], ModelRequest
    )


def deliver_queued_messages(effective_ui: AnyUI | None) -> None:
    """Hand the ready queued messages to this run, on a checkpoint boundary.

    A message typed while a turn runs joins that turn here instead of waiting
    for it to end: the history is complete, so the request being assembled reads
    it. Only entries the queue calls ready go — not the one the user is editing,
    and none inside its grace window — and nothing is interrupted, since the
    model is asking again anyway. A UI that cannot deliver (a custom one, or one
    with no queue) reports that nothing moved.

    Nothing is caught here: delivering is queue bookkeeping plus a UI's echo
    redraw, and each of those guards its own failure — swallowing a new class of
    error to keep the turn alive would hide the reason it was thrown.
    """
    if effective_ui is not None:
        effective_ui.input.deliver_queued_messages_early()
