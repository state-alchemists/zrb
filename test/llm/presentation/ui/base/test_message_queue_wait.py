"""A queued message ends a blocked wait without taking anything off the queue.

The wait watches the queue for the user's words; reading them stays the turn's
business at its next model request. So the trigger has to be visible without
being consumed — a wait that popped the entry would be a wait that answered for
the turn.
"""

import asyncio
import time

import pytest

from zrb.llm.presentation.ui.base import message_queue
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


def make_exec_entry() -> QueuedMessage:
    async def run() -> None:
        pass

    return QueuedMessage(text="/exec ls", attachments=[], kind="exec", run=run)


@pytest.mark.asyncio
async def test_a_ready_wait_holds_an_entry_inside_its_grace_window():
    """Ending on Enter sends the next request without the words: hold first."""
    queue = MessageQueue()
    entry = make_entry()
    queue.put_nowait(entry)
    entry.queued_at = time.monotonic()
    waiter = asyncio.ensure_future(queue.wait_for_a_ready_item(grace=0.2))
    await asyncio.sleep(0.05)

    assert not waiter.done()
    await asyncio.wait_for(waiter, 1)
    assert queue.deliverable(time.monotonic(), grace=0.2)


@pytest.mark.asyncio
async def test_a_ready_wait_returns_at_once_for_an_entry_past_its_grace():
    queue = MessageQueue()
    entry = make_entry()
    queue.put_nowait(entry)
    entry.queued_at = time.monotonic() - 5

    await asyncio.wait_for(queue.wait_for_a_ready_item(grace=1.0), 0.1)


@pytest.mark.asyncio
async def test_a_ready_wait_holds_an_entry_the_user_is_editing():
    queue = MessageQueue()
    entry = make_entry()
    queue.put_nowait(entry)
    entry.queued_at = time.monotonic() - 5
    entry.is_being_edited = True
    waiter = asyncio.ensure_future(queue.wait_for_a_ready_item(grace=0.0))
    await asyncio.sleep(0.15)

    assert not waiter.done()
    entry.is_being_edited = False
    await asyncio.wait_for(waiter, 1)


@pytest.mark.asyncio
async def test_a_ready_wait_is_not_ended_by_an_exec_job():
    """No checkpoint delivers an `/exec` job: ending the wait for one would say
    the user wrote when nobody did, and say it again on every retry."""
    queue = MessageQueue()
    queue.put_nowait(make_exec_entry())
    waiter = asyncio.ensure_future(queue.wait_for_a_ready_item(grace=0.0))
    await asyncio.sleep(0.15)

    assert not waiter.done()
    waiter.cancel()


@pytest.mark.asyncio
async def test_a_message_behind_an_exec_job_waits_without_polling(
    monkeypatch,
):
    """A message behind an `/exec` barrier suspends on queue mutation instead
    of busy-polling, and wakes as soon as the barrier is popped."""
    queue = MessageQueue()
    exec_entry = make_exec_entry()
    queue.put_nowait(exec_entry)
    entry = make_entry()
    queue.put_nowait(entry)
    entry.queued_at = time.monotonic() - 5
    sleeps: list[float] = []
    real_sleep = asyncio.sleep

    async def record_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    monkeypatch.setattr(message_queue.asyncio, "sleep", record_sleep)
    waiter = asyncio.ensure_future(queue.wait_for_a_ready_item(grace=1.0))
    await real_sleep(0)
    assert not waiter.done()
    assert sleeps == []

    # Removing the `/exec` barrier unblocks the waiter immediately.
    queue.remove(exec_entry)
    await asyncio.wait_for(waiter, 1)
    assert sleeps == []
