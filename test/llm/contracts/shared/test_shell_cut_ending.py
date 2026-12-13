"""What ends a blocked wait, and which ending wins when two land at once.

Three of the four endings are events — the work finishing, the run's cut, and a
message landing in the queue — and the ceiling is what a wait falls back on when
none of them happens. The ending is reported rather than assumed because the
four are not the same news: an exit carries a result, a message and a cut mean
"read what arrived, then wait again", and a ceiling means nothing happened.
"""

import asyncio

import pytest

from zrb.llm.contracts.shared.shell_cut import (
    ShellCutSignal,
    WaitEnding,
    current_shell_cut_signal,
    wait_for_ending,
)


@pytest.fixture
def signal():
    """This run's cut signal, bound and unbound around the test."""
    bound = ShellCutSignal()
    token = current_shell_cut_signal.set(bound)
    yield bound
    current_shell_cut_signal.reset(token)


async def _let_end(task: asyncio.Task) -> None:
    """Finish a task a test stopped waiting on, so the loop closes clean."""
    if not task.done():
        task.cancel()
    await asyncio.gather(task, return_exceptions=True)


class _CutAsTheWorkEnds(ShellCutSignal):
    """A cut that lands exactly as the work finishes.

    `poll` consumes a finished handle, so an interruption notice over an exit
    would send the caller back to one that is already gone.
    """

    def __init__(self, work: asyncio.Task) -> None:
        super().__init__()
        self._work = work

    async def wait_for_cut(self, generation: int) -> None:
        self._work.cancel()


@pytest.mark.asyncio
async def test_a_finished_task_ends_the_wait():
    work = asyncio.ensure_future(asyncio.sleep(0))

    ending = await wait_for_ending({work}, seconds=5)

    assert ending is WaitEnding.EXITED


@pytest.mark.asyncio
async def test_the_ceiling_ends_a_wait_nothing_else_ends():
    work = asyncio.ensure_future(asyncio.sleep(30))

    ending = await wait_for_ending({work}, seconds=0.05)

    assert ending is WaitEnding.CEILING
    # A wait is not work: the ceiling stops the waiting, never the work.
    assert not work.done()
    await _let_end(work)


@pytest.mark.asyncio
async def test_a_cut_ends_the_wait(signal):
    work = asyncio.ensure_future(asyncio.sleep(30))
    asyncio.get_running_loop().call_later(0.01, signal.cut)

    ending = await wait_for_ending({work}, seconds=5)

    assert ending is WaitEnding.CUT
    assert not work.done()
    await _let_end(work)


@pytest.mark.asyncio
async def test_a_queued_message_ends_the_wait():
    arrived = asyncio.Event()
    work = asyncio.ensure_future(asyncio.sleep(30))
    asyncio.get_running_loop().call_later(0.01, arrived.set)

    ending = await wait_for_ending({work}, seconds=5, message_queued=arrived.wait())

    assert ending is WaitEnding.MESSAGE
    assert not work.done()
    await _let_end(work)


@pytest.mark.asyncio
async def test_a_queue_that_already_holds_a_message_ends_the_wait_at_once():
    """The user's words are the reason to stop waiting, whether they were
    typed a second ago or while the tool was being assembled."""
    arrived = asyncio.Event()
    arrived.set()
    work = asyncio.ensure_future(asyncio.sleep(30))

    ending = await wait_for_ending({work}, seconds=5, message_queued=arrived.wait())

    assert ending is WaitEnding.MESSAGE
    await _let_end(work)


@pytest.mark.asyncio
async def test_a_wait_with_no_queue_goes_on_without_that_trigger():
    """A caller with no session has nothing to hear from: no queue, no ending."""
    work = asyncio.ensure_future(asyncio.sleep(30))

    ending = await wait_for_ending({work}, seconds=0.05, message_queued=None)

    assert ending is WaitEnding.CEILING
    await _let_end(work)


@pytest.mark.asyncio
async def test_an_exit_that_lands_with_the_cut_is_reported_as_the_exit():
    work = asyncio.ensure_future(asyncio.sleep(30))
    current_shell_cut_signal.set(_CutAsTheWorkEnds(work))

    ending = await wait_for_ending({work}, seconds=5)

    assert ending is WaitEnding.EXITED
    assert work.done()


@pytest.mark.asyncio
async def test_the_ending_leaves_no_task_of_its_own_behind():
    """The wait reaps the tasks it started before it reports, so a loop that
    closes right after it finds nothing destroyed while pending."""
    arrived = asyncio.Event()
    work = asyncio.ensure_future(asyncio.sleep(30))
    asyncio.get_running_loop().call_later(0.01, arrived.set)

    await wait_for_ending({work}, seconds=5, message_queued=arrived.wait())

    ours = {asyncio.current_task(), work}
    assert asyncio.all_tasks() - ours == set()
    await _let_end(work)
