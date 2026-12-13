"""A queued message ends a blocked wait without taking anything off the queue.

The wait watches the queue for the user's words; reading them stays the turn's
business at its next model request. So the trigger has to be visible without
being consumed — a wait that popped the entry would be a wait that answered for
the turn.
"""

import asyncio

import pytest

from zrb.llm.presentation.ui.base.message_queue import MessageQueue, QueuedMessage


def make_entry(text: str = "hello") -> QueuedMessage:
    async def run() -> None:
        pass

    return QueuedMessage(text=text, attachments=[], kind="message", run=run)


@pytest.mark.asyncio
async def test_a_queue_that_holds_an_entry_returns_at_once():
    queue = MessageQueue()
    entry = make_entry()
    queue.put_nowait(entry)

    await asyncio.wait_for(queue.wait_for_an_item(), 1)

    assert queue.pending() == (entry,)


@pytest.mark.asyncio
async def test_an_empty_queue_keeps_the_wait_going_until_an_entry_arrives():
    queue = MessageQueue()
    waiter = asyncio.ensure_future(queue.wait_for_an_item())
    await asyncio.sleep(0.01)

    assert not waiter.done()
    queue.put_nowait(make_entry())

    await asyncio.wait_for(waiter, 1)


@pytest.mark.asyncio
async def test_the_wait_takes_nothing_off_the_queue():
    queue = MessageQueue()
    entry = make_entry()
    queue.put_nowait(entry)

    await queue.wait_for_an_item()

    assert queue.qsize() == 1
    assert queue.peek_latest() is entry
    assert queue.get_nowait() is entry
