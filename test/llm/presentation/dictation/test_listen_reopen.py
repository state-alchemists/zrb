"""`MicrophoneSource` reopening a stream that died.

A stream that dies the moment it is reopened — the page's route that ends as it
is answered, a device PortAudio lost — must not be reopened in a loop: each
death waits longer, up to a maximum, and a stream that held for a while starts
the count over. The clock and the streams are fakes; no audio device is
touched.
"""

import logging
from types import SimpleNamespace

import pytest

from zrb.llm.presentation.dictation import listen_capture
from zrb.llm.presentation.dictation.listen_capture import (
    Backlog,
    CapturedBlock,
    MicrophoneSource,
    OverflowReport,
)


class FakeStream:
    def __init__(self):
        self.active = True
        self.close_count = 0

    def close(self):
        self.close_count += 1


class Harness:
    """A source over fake streams and a clock the test moves."""

    def __init__(self, monkeypatch, watcher=None):
        self.now = 1000.0
        monkeypatch.setattr(
            listen_capture, "time", SimpleNamespace(monotonic=lambda: self.now)
        )
        self.streams: list[FakeStream] = []
        self.backlog = Backlog(0)
        self.source = MicrophoneSource(
            self._open, self.backlog, OverflowReport(), watcher, read_timeout=0.001
        )

    async def _open(self, **options):
        stream = FakeStream()
        self.streams.append(stream)
        return stream

    async def kill_and_read(self, after=0.0):
        """The current stream stops *after* seconds, and one read finds it."""
        self.now += after
        self.streams[-1].active = False
        return await self.source.read()


@pytest.mark.asyncio
async def test_a_stream_that_died_after_a_while_is_reopened_at_once(monkeypatch):
    harness = Harness(monkeypatch)
    await harness.source.open()

    await harness.kill_and_read(after=60)

    assert len(harness.streams) == 2
    assert harness.streams[0].close_count == 1


@pytest.mark.asyncio
async def test_a_stream_that_keeps_dying_is_reopened_after_a_growing_wait(
    monkeypatch, caplog
):
    harness = Harness(monkeypatch)
    await harness.source.open()
    waits = []

    for _ in range(8):
        before = len(harness.streams)
        await harness.kill_and_read(after=0.1)
        wait = 0.0
        while len(harness.streams) == before:  # the wait is over when it reopens
            harness.now += 0.5
            wait += 0.5
            await harness.source.read()
        waits.append(wait)

    # 0 (first death), then 1, 2, 4, 8, 16, 30, 30: bounded, never a loop.
    assert waits[0] == 0.0
    assert waits[1:] == pytest.approx([1, 2, 4, 8, 16, 30, 30], abs=0.5)


@pytest.mark.asyncio
async def test_no_reopening_happens_before_the_wait_is_over(monkeypatch):
    harness = Harness(monkeypatch)
    await harness.source.open()
    await harness.kill_and_read(after=0.1)  # first death: reopened at once
    await harness.kill_and_read(after=0.1)  # second: waits 1 second

    for _ in range(20):
        await harness.source.read()

    assert len(harness.streams) == 2  # still waiting; the clock has not moved
    assert harness.streams[1].close_count == 1  # closed once, not on every read


@pytest.mark.asyncio
async def test_a_stream_that_held_starts_the_count_over(monkeypatch):
    harness = Harness(monkeypatch)
    await harness.source.open()
    await harness.kill_and_read(after=0.1)
    await harness.kill_and_read(after=0.1)  # now waiting 1 second
    harness.now += 1.5
    await harness.source.read()  # reopened
    assert len(harness.streams) == 3

    await harness.kill_and_read(after=120)  # held for two minutes

    assert len(harness.streams) == 4  # at once, no wait


@pytest.mark.asyncio
async def test_each_reopening_marks_a_gap(monkeypatch):
    harness = Harness(monkeypatch)
    await harness.source.open()

    await harness.kill_and_read(after=60)
    harness.backlog.append(CapturedBlock("audio", False, harness.now))
    captured = await harness.source.read()

    assert captured is not None and captured.follows_gap


@pytest.mark.asyncio
async def test_a_stream_dying_in_a_loop_says_so_with_its_wait(monkeypatch, caplog):
    harness = Harness(monkeypatch)
    await harness.source.open()

    with caplog.at_level(logging.WARNING):
        await harness.kill_and_read(after=0.1)
        await harness.kill_and_read(after=0.1)

    assert "stream died; reopening it" in caplog.text
    assert "died again within" in caplog.text
    assert "reopening it in 1 seconds" in caplog.text


@pytest.mark.asyncio
async def test_a_device_change_reopens_and_ends_a_pending_wait(monkeypatch):
    harness = Harness(monkeypatch, SimpleNamespace(has_changed=lambda: True))
    await harness.source.open()

    await harness.source.read()  # the device change reopens at once

    assert len(harness.streams) == 2
