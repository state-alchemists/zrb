"""The event stream handler of one `agent.run()` call."""

from __future__ import annotations

from typing import TYPE_CHECKING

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


def create_event_stream_handler(
    effective_event_handler: StreamEventHandler | None,
    partial_run: PartialRunAccumulator,
    checkpoint_writer: CheckpointWriter | None = None,
    baseline_len: int = 0,
    unflatten_prefix: tuple[History, int] | None = None,
) -> "EventStreamHandler[None]":
    """Build the `event_stream_handler` for one `agent.run()` call.

    It records the round and feeds the UI's event handler; registering the
    live `RunContext` on the UI is `DeliverQueuedMessages`' job, done before
    the request this stream answers. `checkpoint_writer` is offered a snapshot whenever `ctx.messages` grows and
    ends in a `ModelRequest` — a structurally complete history.
    """
    last_checkpoint_len = baseline_len

    async def _handler(
        ctx: "RunContext[None]", events: AsyncIterable["UIEvent"]
    ) -> None:
        nonlocal last_checkpoint_len
        async for event in events:
            partial_run.record_event(event)
            # Live reference for the crash/cancel fallback in `_execution_loop`.
            partial_run.set_live_history(ctx.messages, unflatten_prefix)
            if effective_event_handler:
                await effective_event_handler(event)
            if _is_checkpoint_boundary(ctx.messages, last_checkpoint_len):
                last_checkpoint_len = len(ctx.messages)
                if checkpoint_writer is not None:
                    # Copy now: the source list keeps growing.
                    checkpoint_writer.submit(
                        list(
                            restore_unflattened_history(ctx.messages, unflatten_prefix)
                        )
                    )

    return _handler


def _is_checkpoint_boundary(messages: History, last_checkpoint_len: int) -> bool:
    # lazy: heavy third-party
    from pydantic_ai.messages import ModelRequest

    return len(messages) > last_checkpoint_len and isinstance(
        messages[-1], ModelRequest
    )
