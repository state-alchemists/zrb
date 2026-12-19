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

    def __init__(self):
        self.began = threading.Event()
        self.release = threading.Event()
        self.closed = threading.Event()
        self.closed_on: list[threading.Thread] = []

    def start(self):
        self.began.set()
        self.release.wait(5)

    def close(self):
        self.closed_on.append(threading.current_thread())
        self.closed.set()


@pytest.mark.asyncio
async def test_a_cancelled_page_microphone_open_is_closed_once_it_lands():
    page_microphone = _SlowPageMicrophone()
    transport = MagicMock()
    transport.open_microphone.return_value = page_microphone

    task = asyncio.create_task(_open_page_microphone(transport, lambda *_: None, 4))
    while not page_microphone.began.is_set():
        await asyncio.sleep(0.001)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    page_microphone.closed.clear()  # the close made at cancellation
    page_microphone.closed_on.clear()
    page_microphone.release.set()  # the start finishes on its thread
    for _ in range(200):
        if page_microphone.closed.is_set():
            break
        await asyncio.sleep(0.01)

    assert page_microphone.closed.is_set()
    # Closing can block; the orphan's close is not made on the event loop.
    assert page_microphone.closed_on[0] is not threading.main_thread()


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
