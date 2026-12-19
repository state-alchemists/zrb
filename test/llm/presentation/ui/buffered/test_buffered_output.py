import asyncio
from unittest.mock import AsyncMock

import pytest

from zrb.llm.presentation.ui.buffered.output import BufferedOutputMixin


class MockBufferedUI(BufferedOutputMixin):
    def __init__(self, flush_interval=0.1, max_buffer_size=10):
        super().__init__(flush_interval=flush_interval, max_buffer_size=max_buffer_size)
        self.sent = []
        self.send_mock = AsyncMock()

    async def send_buffered(self, text: str):
        self.sent.append(text)
        await self.send_mock(text)


@pytest.mark.asyncio
async def test_buffer_output():
    ui = MockBufferedUI(max_buffer_size=100)

    ui.buffer_output("hello")
    assert ui.buffer == ["hello"]

    ui.buffer_output("\r⠇ ")
    assert ui.buffer == ["hello"]  # ignored

    ui.buffer_output("world \r")
    assert ui.buffer == ["hello", "world "]

    ui.buffer_output("spinner ⠇")
    assert ui.buffer == ["hello", "world ", "spinner"]

    ui.buffer_output("\r🔄 Prepare tool parameters ⠇")
    assert "Prepare tool parameters" not in ui.buffer[-1]


@pytest.mark.asyncio
async def test_auto_flush_on_max_size():
    ui = MockBufferedUI(max_buffer_size=5)

    ui.buffer_output("123")
    assert ui.buffer == ["123"]
    assert len(ui.sent) == 0

    ui.buffer_output("456")
    # Buffer is now 6 bytes > max_buffer_size=5, creates a task to flush

    # Wait for the background task to flush
    await asyncio.sleep(0.01)

    assert ui.buffer == []
    assert len(ui.sent) == 1
    assert ui.sent[0] == "123456"


@pytest.mark.asyncio
async def test_flush_loop_and_stop():
    ui = MockBufferedUI(flush_interval=0.01)

    assert not ui.has_flush_task
    assert ui.flush_interval == 0.01

    await ui.start_flush_loop()
    assert ui.has_flush_task

    ui.buffer_output("hello")

    # Wait for loop to flush
    await asyncio.sleep(0.02)
    assert ui.buffer == []
    assert ui.sent == ["hello"]

    ui.buffer_output("world")
    await ui.stop_flush_loop()

    # Stopping should do a final flush
    assert ui.buffer == []
    assert len(ui.sent) == 2
    assert ui.sent[1] == "world"


@pytest.mark.asyncio
async def test_start_flush_loop_cancels_prior_loop():
    """B18: a second start_flush_loop must cancel the first so only one loop
    runs — otherwise the orphaned loop would double-flush each interval.

    Observed publicly: with two starts and one buffered item, the item is
    flushed exactly once (a single send), not twice.
    """
    ui = MockBufferedUI(flush_interval=0.01)

    await ui.start_flush_loop()
    await ui.start_flush_loop()  # must cancel the first loop
    assert ui.has_flush_task

    ui.buffer_output("hello")
    await asyncio.sleep(0.03)  # several intervals elapse

    await ui.stop_flush_loop()
    # Exactly one send: a leaked second loop would have flushed an empty buffer
    # harmlessly, but the single buffered item must appear exactly once.
    assert ui.sent == ["hello"]


@pytest.mark.asyncio
async def test_stop_flush_loop_clears_flush_task():
    """B18: after stopping, has_flush_task reports no active loop."""
    ui = MockBufferedUI(flush_interval=0.01)

    await ui.start_flush_loop()
    assert ui.has_flush_task

    await ui.stop_flush_loop()
    assert not ui.has_flush_task


@pytest.mark.asyncio
async def test_send_buffered_not_implemented():
    class IncompleteUI(BufferedOutputMixin):
        pass

    ui = IncompleteUI(max_buffer_size=1)
    ui.buffer_output("test")
    # Buffer output should have created an auto-flush task
    # We can await stop_flush_loop which awaits the final flush task
    with pytest.raises(NotImplementedError):
        await ui.stop_flush_loop()


class SlowBufferedUI(MockBufferedUI):
    """A channel whose send waits for the test to let it finish."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.release = asyncio.Event()
        self.started = asyncio.Event()

    async def send_buffered(self, text: str):
        self.started.set()
        await self.release.wait()
        await super().send_buffered(text)


@pytest.mark.asyncio
async def test_rapid_streaming_keeps_one_flush_in_flight_and_loses_nothing():
    ui = SlowBufferedUI(max_buffer_size=5)

    ui.buffer_output("123456")
    await asyncio.wait_for(ui.started.wait(), 1)
    in_flight = len(asyncio.all_tasks())
    for chunk in ("aaaaaa", "bbbbbb", "cccccc"):
        ui.buffer_output(chunk)

    assert len(asyncio.all_tasks()) == in_flight  # not one more task per chunk

    ui.release.set()
    await asyncio.sleep(0.05)

    assert "".join(ui.sent) == "123456aaaaaabbbbbbcccccc"
    assert ui.buffer == []


@pytest.mark.asyncio
async def test_flush_loop_survives_a_failing_send():
    ui = MockBufferedUI(flush_interval=0.01)
    ui.send_mock.side_effect = [RuntimeError("transient"), None]
    await ui.start_flush_loop()

    ui.buffer_output("first")
    await asyncio.sleep(0.05)
    ui.buffer_output("second")
    await asyncio.sleep(0.05)
    await ui.stop_flush_loop()

    assert ui.sent == ["first", "second"]
