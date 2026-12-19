"""A microphone being opened is closed when its opening is cancelled.

`asyncio.CancelledError` is not an `Exception`, so the error paths of the
opening did not see it: a Ctrl+C or a cancelled task during startup left the
page's reading thread, or the macOS audio engine, running with nothing to close
it.
"""

import asyncio
import threading
from unittest.mock import MagicMock, patch

import pytest

from zrb.llm.presentation.dictation import microphone as microphone_module
from zrb.llm.presentation.dictation.microphone import (
    _open_page_microphone,
    _start_echo_cancelled_microphone,
)


class _SlowPageMicrophone:
    """A page microphone whose `start` waits until the test lets it finish."""

    def __init__(self, start_error=None):
        self.began = threading.Event()
        self.release = threading.Event()
        self.closed = threading.Event()
        self.closed_on: list[threading.Thread] = []
        self._start_error = start_error

    def start(self):
        self.began.set()
        self.release.wait(5)
        if self._start_error is not None:
            raise self._start_error

    def close(self):
        self.closed_on.append(threading.current_thread())
        self.closed.set()


async def _cancel_while_starting(page_microphone):
    transport = MagicMock()
    transport.open_microphone.return_value = page_microphone
    task = asyncio.create_task(_open_page_microphone(transport, lambda *_: None, 4))
    while not page_microphone.began.is_set():
        await asyncio.sleep(0.001)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def _let_the_start_finish(page_microphone):
    page_microphone.release.set()
    for _ in range(200):
        if page_microphone.closed.is_set():
            break
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.1)  # a second close, if one were coming, has landed


@pytest.mark.asyncio
async def test_a_cancelled_page_microphone_open_is_closed_once_it_lands():
    """Closing at the cancellation would race the start still running on its
    thread, and the start's own close would make it twice: the one close is made
    when the start has ended, off the event loop."""
    page_microphone = _SlowPageMicrophone()

    await _cancel_while_starting(page_microphone)
    assert not page_microphone.closed.is_set(), "not before the start has ended"
    await _let_the_start_finish(page_microphone)

    assert len(page_microphone.closed_on) == 1
    assert page_microphone.closed_on[0] is not threading.main_thread()


@pytest.mark.asyncio
async def test_a_cancelled_open_whose_start_then_fails_is_closed_once():
    """A start that fails may have left its response open: still closed, once."""
    page_microphone = _SlowPageMicrophone(start_error=RuntimeError("no route"))

    await _cancel_while_starting(page_microphone)
    await _let_the_start_finish(page_microphone)

    assert len(page_microphone.closed_on) == 1


@pytest.mark.asyncio
async def test_a_failed_open_is_closed_once_and_raised():
    page_microphone = _SlowPageMicrophone(start_error=RuntimeError("no route"))
    page_microphone.release.set()
    transport = MagicMock()
    transport.open_microphone.return_value = page_microphone

    with pytest.raises(RuntimeError, match="no route"):
        await _open_page_microphone(transport, lambda *_: None, 4)

    assert len(page_microphone.closed_on) == 1


@pytest.mark.asyncio
async def test_a_cancelled_echo_cancelled_open_closes_the_engine():
    engine = MagicMock()

    async def never_hears(_timeout):
        await asyncio.sleep(60)

    engine.confirm_audio = never_hears
    with (
        patch.object(
            microphone_module, "import_audio", return_value=(MagicMock(), None)
        ),
        patch.object(microphone_module, "EchoCancelledMicrophone", return_value=engine),
    ):
        task = asyncio.create_task(_start_echo_cancelled_microphone(lambda *_: None, 4))
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    engine.start.assert_called_once()
    engine.close.assert_called_once()


@pytest.mark.asyncio
async def test_a_cancelled_echo_cancelled_open_closes_off_the_event_loop():
    """Closing voice processing waits on Core Audio; on the loop it would freeze
    the UI."""
    engine = MagicMock()
    closed_on = []
    engine.close.side_effect = lambda: closed_on.append(threading.current_thread())

    async def never_hears(_timeout):
        await asyncio.sleep(60)

    engine.confirm_audio = never_hears
    with (
        patch.object(
            microphone_module, "import_audio", return_value=(MagicMock(), None)
        ),
        patch.object(microphone_module, "EchoCancelledMicrophone", return_value=engine),
    ):
        task = asyncio.create_task(_start_echo_cancelled_microphone(lambda *_: None, 4))
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert closed_on and closed_on[0] is not threading.main_thread()
