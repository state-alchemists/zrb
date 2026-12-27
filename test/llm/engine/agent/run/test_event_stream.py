"""The stream handler registers the live run; it does not hand messages over.

`deliver_queued_messages` lets the UI deliver what the queue calls ready. What
those entries are is the queue's business (see `test_message_queue_delivery`);
when it is called is `DeliverQueuedMessages`' (see `test_queue_checkpoint`).
"""

from unittest.mock import MagicMock

import pytest
from pydantic_ai.messages import ModelRequest, ModelResponse

from zrb.llm.engine.agent.run.event_stream import (
    create_event_stream_handler,
    deliver_queued_messages,
)
from zrb.llm.engine.agent.run.partial_run import PartialRunAccumulator
from zrb.llm.presentation.ui.fallback.std_ui import StdUI


def _handler(ui):
    return create_event_stream_handler(
        effective_ui=ui,
        effective_event_handler=None,
        partial_run=PartialRunAccumulator(),
    )


async def _drive(handler, messages):
    ctx = MagicMock()
    ctx.messages = messages

    async def events():
        yield ModelResponse([])

    await handler(ctx, events())
    return ctx


def test_a_ui_that_cannot_deliver_is_skipped():
    """A UI with no queue moves nothing, and no UI at all is skipped: the run
    goes on."""
    deliver_queued_messages(StdUI())
    deliver_queued_messages(None)


def test_delivery_asks_the_ui_to_take_what_is_ready():
    ui = MagicMock()
    ui.input = ui.tools = ui
    deliver_queued_messages(ui)

    ui.deliver_queued_messages_early.assert_called_once_with()


@pytest.mark.asyncio
async def test_the_stream_hands_nothing_over():
    """A round's first event arrives once its request was sent, so a message
    handed over here waited a round; `DeliverQueuedMessages` does it before the
    request is built (see `test_queue_checkpoint`)."""
    ui = MagicMock()
    ui.input = ui.tools = ui
    handler = _handler(ui)

    await _drive(handler, [ModelRequest([]), ModelResponse([]), ModelRequest([])])

    ui.deliver_queued_messages_early.assert_not_called()
