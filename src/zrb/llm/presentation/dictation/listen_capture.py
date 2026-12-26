"""The capture side of `listen`: blocks the audio callback delivers, the backlog
they wait in, and the microphone stream that is reopened when it stops.

`listen.py` owns the loop that reads them; `listen_blocks.py` what is done with
each one.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from functools import partial
from typing import TYPE_CHECKING, Any

from zrb.llm.presentation.dictation.microphone import (
    close_microphone,
    is_echo_cancelled_stream,
)

if TYPE_CHECKING:
    from zrb.llm.contracts.util.audio_devices import DeviceWatcher

logger = logging.getLogger(__name__)

# How long a drop of captured audio waits before it is reported again.
_OVERFLOW_REPORT_SECONDS = 5.0
# A stream that dies within this long of opening was never working: the page's
# route that ends as it is answered, a device PortAudio lost. One that lived
# longer died of something that happened to it, and is reopened at once.
_STABLE_STREAM_SECONDS = 10.0
# The wait before reopening a stream that keeps dying at once: it doubles with
# each death from the second, up to the maximum, and starts over after a stable
# stream.
_REOPEN_BACKOFF_SECONDS = 1.0
_REOPEN_BACKOFF_MAX_SECONDS = 30.0
_ECHO_CANCEL_DIED = (
    "macOS stopped voice processing (the audio devices changed); listening "
    "without echo cancellation until the microphone is opened again"
)


@dataclass(frozen=True)
class CapturedBlock:
    """One microphone block, captured by *captured_at*, while zrb was
    speaking (*is_echo*) or not. A block *follows_gap* when older blocks
    before it were dropped."""

    block: Any
    is_echo: bool
    captured_at: float
    follows_gap: bool = False


class MicrophoneSource:
    """The open microphone stream and the blocks it delivers. `read` reopens the
    stream when the audio devices change or it dies, and marks the gap so the
    reader never joins audio across it. A stream that dies again soon after each
    reopening is reopened after a growing wait, not in a loop."""

    def __init__(
        self,
        open_stream: Callable[..., Awaitable[Any]],
        backlog: "Backlog",
        overflow: "OverflowReport",
        watcher: "DeviceWatcher | None",
        read_timeout: float,
    ) -> None:
        self._open_stream = open_stream
        self._backlog = backlog
        self._overflow = overflow
        self._watcher = watcher
        self._read_timeout = read_timeout
        self._stream: Any = None
        self._opened_at = 0.0
        # Deaths in a row of a stream that had not lived `_STABLE_STREAM_SECONDS`.
        self._quick_deaths = 0
        # While a dead stream waits out its backoff: when to reopen it.
        self._reopen_at: float | None = None

    async def open(self) -> None:
        await self._start_stream()

    async def read(self) -> CapturedBlock | None:
        """The oldest captured block, or ``None`` if none arrived in time."""
        self._overflow.warn_if_dropped()
        captured = await self._backlog.get(timeout=self._read_timeout)
        if self._watcher is not None and self._watcher.has_changed():
            await self._reopen_after_device_change()
        if captured is None:
            await self._reopen_if_dead()
        return captured

    async def close(self) -> None:
        """Close the stream; one that fails to release must not take the
        caller's transcript or its own error with it."""
        await close_microphone(self._stream.close, "the microphone")

    async def _reopen_after_device_change(self) -> None:
        logger.warning("The audio devices changed; reopening it")
        await close_microphone(self._stream.close, "the old microphone")
        self._backlog.mark_gap()
        await self._start_stream()

    async def _start_stream(self) -> None:
        self._stream = await self._open_stream()
        self._opened_at = time.monotonic()
        self._reopen_at = None

    async def _reopen_if_dead(self) -> None:
        """Reopen a dead stream, once its backoff is over. The wait is not slept
        here: each `read` that finds nothing comes back to check, so the caller
        keeps watching whether to stop."""
        if self._reopen_at is None:
            if self._stream.active:
                return
            await self._retire_dead_stream()
        if self._reopen_at is not None and time.monotonic() >= self._reopen_at:
            self._backlog.mark_gap()
            await self._start_stream()

    async def _retire_dead_stream(self) -> None:
        """Close the dead stream and decide when to reopen it."""
        now = time.monotonic()
        if now - self._opened_at >= _STABLE_STREAM_SECONDS:
            self._quick_deaths = 0
        self._quick_deaths += 1
        wait = _get_reopen_wait(self._quick_deaths)
        if wait:
            logger.warning(
                f"The microphone stream died again within "
                f"{_STABLE_STREAM_SECONDS:g} seconds of opening; "
                f"reopening it in {wait:g} seconds"
            )
        else:
            logger.warning("The microphone stream died; reopening it")
        await close_microphone(self._stream.close, "the dead microphone")
        if is_echo_cancelled_stream(self._stream):
            logger.warning(_ECHO_CANCEL_DIED)
            self._open_stream = partial(self._open_stream, is_echo_cancelled=False)
        self._reopen_at = now + wait


def _get_reopen_wait(quick_deaths: int) -> float:
    """Seconds to wait before reopening after the *quick_deaths*-th death in a
    row: none for the first, then doubling up to the maximum."""
    if quick_deaths < 2:
        return 0.0
    return min(
        _REOPEN_BACKOFF_SECONDS * 2 ** (quick_deaths - 2),
        _REOPEN_BACKOFF_MAX_SECONDS,
    )


class Backlog:
    """Captured blocks waiting to be read, at most *max_blocks* of them
    (``0``: no limit). When the oldest is dropped, the block now first is
    marked as following a gap, so the reader never joins audio across it.

    Touched only from the event loop's thread: the audio callback hands
    blocks over with `call_soon_threadsafe`.
    """

    def __init__(self, max_blocks: int) -> None:
        self._max_blocks = max_blocks
        self._blocks: deque[CapturedBlock] = deque()
        self._arrived = asyncio.Event()
        self._is_after_gap = False

    def mark_gap(self) -> None:
        """The next block to arrive follows audio that was never captured."""
        self._is_after_gap = True

    def append(self, captured: CapturedBlock) -> None:
        if self._is_after_gap:
            captured = replace(captured, follows_gap=True)
            self._is_after_gap = False
        if self._max_blocks and len(self._blocks) >= self._max_blocks:
            self._blocks.popleft()
            if self._blocks:
                self._blocks[0] = replace(self._blocks[0], follows_gap=True)
            else:
                captured = replace(captured, follows_gap=True)
        self._blocks.append(captured)
        self._arrived.set()

    async def get(self, timeout: float) -> CapturedBlock | None:
        """The oldest block, or ``None`` if none arrives within *timeout*."""
        while not self._blocks:
            self._arrived.clear()
            try:
                await asyncio.wait_for(self._arrived.wait(), timeout=timeout)
            except asyncio.TimeoutError:
                return None
        return self._blocks.popleft()


class OverflowReport:
    """Audio the microphone dropped: noted by the audio callback, warned about by
    the event loop. Logging can block, which would make the callback late for the
    blocks that follow, so the callback only notes."""

    def __init__(self) -> None:
        self._noted_at = 0.0
        self._warned_at = 0.0

    def note_overflow(self, status: object) -> None:
        """Note a drop PortAudio reports (`status.input_overflow`), at most once
        per `_OVERFLOW_REPORT_SECONDS`."""
        if status is None or not getattr(status, "input_overflow", False):
            return
        now = time.monotonic()
        if now - self._noted_at >= _OVERFLOW_REPORT_SECONDS:
            self._noted_at = now

    def warn_if_dropped(self) -> None:
        """Warn about a noted drop not warned about yet. Runs on the event loop,
        where logging is safe."""
        if self._noted_at <= self._warned_at:
            return
        self._warned_at = self._noted_at
        logger.warning("The microphone dropped audio it could not capture in time")
