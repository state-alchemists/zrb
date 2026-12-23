"""A quiet chat is offered one compaction job, through the queue itself."""

import asyncio
import time

import pytest

from zrb.config.config import CFG
from zrb.llm.presentation.ui.base.message_queue import MessageQueue, QueuedMessage

#: Short enough for a test to wait out, long enough to tell "before" from "after".
_DELAY_MINUTES = 0.05 / 60


def _entry(text: str, kind: str = "message") -> QueuedMessage:
    async def run():
        pass

    return QueuedMessage(text=text, attachments=[], kind=kind, run=run)


class _IdleJobs:
    """Builds the idle job and counts how often the queue asked for one."""

    def __init__(self):
        self.built: list[QueuedMessage] = []

    def __call__(self) -> QueuedMessage:
        job = _entry("", kind="compact")
        self.built.append(job)
        return job


@pytest.fixture
def short_delay(monkeypatch):
    monkeypatch.setattr(
        CFG, "LLM_IDLE_COMPACTION_DELAY_MINUTES", _DELAY_MINUTES, raising=False
    )


async def _next(queue: MessageQueue, jobs: _IdleJobs, timeout: float = 1.0):
    return await asyncio.wait_for(queue.get_ready_or_idle(jobs), timeout)


@pytest.mark.asyncio
async def test_a_quiet_chat_is_offered_one_compaction_job(short_delay):
    queue = MessageQueue()
    queue.last_turn_finished_at = time.monotonic()
    jobs = _IdleJobs()

    entry = await _next(queue, jobs)

    assert jobs.built == [entry]
    assert not entry.is_editable, "a typed message never merges into the job"
    queue.task_done()
    with pytest.raises(asyncio.TimeoutError):
        await _next(queue, jobs, timeout=0.2)
    assert len(jobs.built) == 1, "one offer per quiet spell"


@pytest.mark.asyncio
async def test_another_turn_renews_the_offer(short_delay):
    queue = MessageQueue()
    queue.last_turn_finished_at = time.monotonic()
    jobs = _IdleJobs()
    await _next(queue, jobs)
    queue.task_done()

    queue.last_turn_finished_at = time.monotonic()
    await _next(queue, jobs)

    assert len(jobs.built) == 2


@pytest.mark.asyncio
async def test_a_message_that_arrives_first_is_taken_instead(monkeypatch):
    monkeypatch.setattr(CFG, "LLM_IDLE_COMPACTION_DELAY_MINUTES", 1.0, raising=False)
    queue = MessageQueue()
    queue.last_turn_finished_at = time.monotonic()
    jobs = _IdleJobs()
    typed = _entry("hello")

    waiting = asyncio.ensure_future(_next(queue, jobs))
    await asyncio.sleep(0.05)
    queue.put_nowait(typed)

    assert await waiting is typed
    assert jobs.built == []


@pytest.mark.asyncio
async def test_nothing_is_offered_before_the_first_turn(short_delay):
    """A history loaded from disk has no request in this process to fork."""
    queue = MessageQueue()
    jobs = _IdleJobs()

    with pytest.raises(asyncio.TimeoutError):
        await _next(queue, jobs, timeout=0.2)

    assert jobs.built == []


@pytest.mark.asyncio
async def test_a_delay_of_zero_turns_it_off(monkeypatch):
    monkeypatch.setattr(CFG, "LLM_IDLE_COMPACTION_DELAY_MINUTES", 0.0, raising=False)
    queue = MessageQueue()
    queue.last_turn_finished_at = time.monotonic() - 3600
    jobs = _IdleJobs()

    with pytest.raises(asyncio.TimeoutError):
        await _next(queue, jobs, timeout=0.2)

    assert jobs.built == []
