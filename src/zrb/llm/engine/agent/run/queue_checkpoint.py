"""Where a message typed mid-turn joins the turn: before each model request.

The message queue holds what the user typed while the turn ran (ADR-0231). It
has to reach the run before the next request is built, or the request goes out
without it. The stream handler is too late for that: its first event of a round
arrives once the request has been sent, so a message handed over there waits a
whole round — and a wait that stopped because the user wrote returns a notice
saying so, with no message behind it.

pydantic-ai drains what is enqueued for a run at two points of each request
step: before the history pass, and in `before_model_request`. Its drain is the
outermost capability, so its `before_model_request` runs ahead of any of ours,
and content enqueued from there waits for the next request. A `process_history`
hook runs between the two: what it enqueues is drained into the request being
prepared. So the hand-over lives there, and returns the history untouched.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pydantic_ai.capabilities import AbstractCapability

from zrb.llm.contracts.shared.shell_cut import get_run_shell_cut_signal

if TYPE_CHECKING:
    from pydantic_ai import RunContext

    from zrb.llm.contracts.types import ModelMessage
    from zrb.llm.presentation.ui.any_ui import AnyUI


class DeliverQueuedMessages(AbstractCapability[Any]):
    """Hand the ready queued messages to the run before each model request.

    One instance belongs to one run. It registers the run's context on the UI
    first, so the very first request of a round can take a message too. The
    caller clears it once `agent.run()` returns.
    """

    def __init__(self, effective_ui: "AnyUI | None") -> None:
        self._effective_ui = effective_ui

    async def process_history(
        self, ctx: "RunContext[Any]", messages: "list[ModelMessage]"
    ) -> "list[ModelMessage]":
        set_active_run_context(self._effective_ui, ctx)
        deliver_queued_messages(self._effective_ui)
        return messages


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


def deliver_queued_messages(effective_ui: AnyUI | None) -> None:
    """Hand the ready queued messages to this run.

    A message typed while a turn runs joins that turn here instead of waiting
    for it to end. `DeliverQueuedMessages` calls it before each request is
    built, so the request reads it. Only entries the queue calls ready go — not the one the user is editing,
    and none inside its grace window — and nothing is interrupted, since the
    model is asking again anyway. A UI that cannot deliver (a custom one, or one
    with no queue) reports that nothing moved.

    Nothing is caught here: delivering is queue bookkeeping plus a UI's echo
    redraw, and each of those guards its own failure — swallowing a new class of
    error to keep the turn alive would hide the reason it was thrown.
    """
    if effective_ui is not None:
        effective_ui.input.deliver_queued_messages_early()
