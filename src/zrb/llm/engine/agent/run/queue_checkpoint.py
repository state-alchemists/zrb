"""Where a message typed mid-turn joins the turn: before each model request.

The message queue holds what the user typed while the turn ran (ADR-0076). It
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

from zrb.llm.engine.agent.run.event_stream import (
    deliver_queued_messages,
    set_active_run_context,
)

if TYPE_CHECKING:
    from pydantic_ai import RunContext

    from zrb.llm.contracts.types import ModelMessage
    from zrb.llm.presentation.ui.any_ui import AnyUI


class DeliverQueuedMessages(AbstractCapability[Any]):
    """Hand the ready queued messages to the run before each model request.

    One instance belongs to one run. It registers the run's context on the UI
    first, so the very first request of a round can take a message too; the
    stream handler registers the same context once events start.
    """

    def __init__(self, effective_ui: "AnyUI | None") -> None:
        self._effective_ui = effective_ui

    async def process_history(
        self, ctx: "RunContext[Any]", messages: "list[ModelMessage]"
    ) -> "list[ModelMessage]":
        set_active_run_context(self._effective_ui, ctx)
        deliver_queued_messages(self._effective_ui)
        return messages
