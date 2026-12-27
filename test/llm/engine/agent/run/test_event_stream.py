"""The stream handler records the round; it does not touch the message queue.

Handing queued messages over, and registering the run on the UI, happen before
each request is built (see `test_queue_checkpoint`).
"""

from unittest.mock import MagicMock

import pytest
from pydantic_ai.messages import ModelRequest, ModelResponse

from zrb.llm.engine.agent.run.event_stream import create_event_stream_handler
from zrb.llm.engine.agent.run.partial_run import PartialRunAccumulator


def _handler(event_handler=None):
    return create_event_stream_handler(
        effective_event_handler=event_handler,
        partial_run=PartialRunAccumulator(),
    )


async def _drive(handler, messages):
    ctx = MagicMock()
    ctx.messages = messages

    async def events():
        yield ModelResponse([])

    await handler(ctx, events())
    return ctx


@pytest.mark.asyncio
async def test_the_stream_only_passes_events_on():
    """A round's first event arrives once its request was sent, so a message
    handed over here waited a round: the stream passes events on and reads
    the history, and leaves the run alone."""
    seen = []

    async def record(event):
        seen.append(event)

    ctx = await _drive(
        _handler(record), [ModelRequest([]), ModelResponse([]), ModelRequest([])]
    )

    assert len(seen) == 1
    assert ctx.mock_calls == []
