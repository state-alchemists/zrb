"""Cutting the microphone stream into utterances by loudness and silence.

`UtteranceCutter` is the pure part — blocks in, finished utterances out — so it
is testable without a microphone. `listen` feeds it from a stream `microphone.py`
opened, and `record` runs one while a button is held; opening the device, echo
cancellation and the messages a failed open prints are that module's.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from collections.abc import AsyncGenerator, Awaitable, Callable
from dataclasses import dataclass, replace
from functools import partial
from typing import TYPE_CHECKING, Any

from zrb.llm.contracts.util.audio_devices import DeviceWatcher
from zrb.llm.presentation.dictation.config import DictationConfig
from zrb.llm.presentation.dictation.cutter import (
    MicState,
    Utterance,
    UtteranceCutter,
    get_block_seconds,
    to_blocks,
    to_pcm,
    to_utterance,
)
from zrb.llm.presentation.dictation.microphone import (
    SAMPLE_RATE,
    close_microphone,
    import_audio,
    is_echo_cancel_usable,
    is_echo_cancelled_stream,
    open_microphone,
)
from zrb.llm.presentation.dictation.words import count_words
from zrb.llm.presentation.page_transport import is_page_voice_selected
from zrb.llm.presentation.speech.player import is_speaking

if TYPE_CHECKING:
    # Annotation-only to avoid importing the backend barrel and its audio
    # dependencies into the capture module.
    from zrb.llm.presentation.dictation.backend.any_transcription_stream import (
        AnyTranscriptionStream,
    )

logger = logging.getLogger(__name__)

# How often the device list is re-read while listening, to follow a microphone
# or speakers being plugged, unplugged or made the default.
DEVICE_WATCH_SECONDS = 2.0
# How long a drop of captured audio waits before it is reported again.
_OVERFLOW_REPORT_SECONDS = 5.0
# How often a push-to-talk recording checks whether to stop.
_RECORD_POLL_SECONDS = 0.1
_ECHO_CANCEL_DIED = (
    "macOS stopped voice processing (the audio devices changed); listening "
    "without echo cancellation until the microphone is opened again"
)


async def listen(
    config: DictationConfig,
    should_listen: Callable[[], bool],
    keep_partial: bool = False,
    on_state: Callable[[MicState], None] | None = None,
    on_barge_in: Callable[[], None] | None = None,
    create_stream: "CreateStream | None" = None,
    on_partial: Callable[[str], None] | None = None,
    on_barge_in_dropped: Callable[[], None] | None = None,
    on_partial_over_zrb: Callable[[bool], None] | None = None,
) -> AsyncGenerator[Utterance, None]:
    """Yield utterances from the default microphone while *should_listen*
    holds; the microphone closes once it stops holding. With *keep_partial*,
    speech cut off by that is yielded too. *on_state* is called with the
    `MicState` whenever it changes, starting with the first block.
    *on_barge_in* is called once per utterance, as soon as it has talked over
    zrb long enough to count as an interruption (`UtteranceCutter`), before
    the utterance ends. *on_partial_over_zrb* receives whether the current
    streamed partial belongs to speech loud over zrb, even when it is too short
    to count as a barge-in.

    With *create_stream* returning a stream (`AnyTranscriptionStream`), each
    utterance is fed to one while it is spoken, handed over on its
    `Utterance.stream`, and *on_partial* sees the transcript so far. Such an
    utterance ends after ``min_silence`` quiet seconds, rather than
    ``silence``, once its transcript does not trail off on a word like "and".

    With barge-in on, blocks captured while zrb speaks are held to the bar
    over its voice (`UtteranceCutter`). *on_barge_in_dropped* is called when
    an utterance reported to *on_barge_in* ends without being yielded (too
    short to keep), so what it paused can resume.

    Audio keeps arriving while the caller handles an utterance (a slow
    transcription), and is kept, since the user may already be saying the
    next thing; but only the newest ``max_backlog`` seconds of it (``0``: no
    limit). When older audio is dropped, any utterance in progress is
    dropped with it rather than spliced across the gap.

    A caller that stops early must close this — `contextlib.aclosing` — or the
    microphone stays open until the generator is finalized.
    """
    np, sd = import_audio()
    loop = asyncio.get_running_loop()
    block_seconds = get_block_seconds(config)
    backlog = _Backlog(to_blocks(config.max_backlog, block_seconds))
    overflow = _OverflowReport()

    def on_audio(indata: Any, frames: int, time_info: Any, status: Any) -> None:
        overflow.stamp(status)
        # Check at capture; queued blocks may be processed after zrb starts speaking.
        captured = _CapturedBlock(indata.copy(), is_speaking(), time.monotonic())
        loop.call_soon_threadsafe(backlog.append, captured)

    blocks = _BlockHandler(
        np,
        config,
        _BlockReports(on_state, on_barge_in, on_barge_in_dropped),
        _UtteranceStreamer(np, create_stream, on_partial, on_partial_over_zrb),
    )
    is_echo_cancelled = is_echo_cancel_usable(config)
    open_stream = partial(
        open_microphone,
        sd,
        on_audio,
        device=config.device or None,
        is_echo_cancelled=is_echo_cancelled,
        blocksize=int(SAMPLE_RATE * block_seconds),
    )
    # The device list is watched only while PortAudio opens its own default,
    # and not for the echo-cancelled microphone: a microphone named in the
    # setting does not move for a speaker being plugged in, and macOS voice
    # processing has its own relation to the devices (it stops on a route
    # change, which `listen` reopens from). Nor for the page's microphone,
    # which is another machine's: what moves here says nothing about it.
    watcher = (
        None
        if config.device or is_echo_cancelled or is_page_voice_selected()
        else DeviceWatcher(sd, DEVICE_WATCH_SECONDS)
    )

    stream = await open_stream()
    try:
        try:
            while should_listen():
                # The overflow warning runs here, on the event loop, where
                # logging cannot make the audio callback late.
                overflow.say()
                item = await backlog.get(timeout=block_seconds * 5)
                if watcher is not None and watcher.has_changed():
                    # A microphone plugged, unplugged or made default: closing
                    # and opening follows the new devices, where hands-free
                    # listening would otherwise carry on with the last one.
                    # The check runs every turn of the loop — blocks arriving
                    # as much as the quiet, where a change mid-speech would
                    # otherwise never meet it.
                    logger.warning("The audio devices changed; reopening it")
                    await close_microphone(stream.close, "the old microphone")
                    backlog.mark_gap()
                    stream = await open_stream()
                if item is None:
                    # PortAudio stops a stream on a host error (an ALSA xrun
                    # or poll failure) and the callback is never called again.
                    if not stream.active:
                        logger.warning("The microphone stream died; reopening it")
                        await close_microphone(stream.close, "the dead microphone")
                        if is_echo_cancelled_stream(stream):
                            # macOS stops voice processing on a route change;
                            # reopening it could die the same way, over and
                            # over, so the session carries on without it.
                            logger.warning(_ECHO_CANCEL_DIED)
                            open_stream = partial(open_stream, is_echo_cancelled=False)
                        # Mark the gap first: the new stream can deliver blocks
                        # while it is still opening off the event loop.
                        backlog.mark_gap()
                        stream = await open_stream()
                    continue
                utterance = await blocks.handle(item)
                if utterance is not None:
                    yield utterance
        finally:
            # An echo-cancelled microphone that fails to release must not
            # take the transcript or the caller's own error with it.
            await close_microphone(stream.close, "the microphone")
        if keep_partial:
            utterance = await blocks.flush(time.monotonic())
            if utterance is not None:
                yield utterance
    finally:
        await blocks.close()


CreateStream = Callable[[], Awaitable["AnyTranscriptionStream | None"]]


class _OverflowReport:
    """Audio the microphone dropped: stamped by the audio callback, said by the
    event loop. Logging can block, which would make the callback late for the
    blocks that follow, so the callback only stamps."""

    def __init__(self) -> None:
        self._stamped_at = 0.0
        self._said_at = 0.0

    def stamp(self, status: object) -> None:
        """Note a drop PortAudio reports (`status.input_overflow`), at most once
        per `_OVERFLOW_REPORT_SECONDS`."""
        if status is None or not getattr(status, "input_overflow", False):
            return
        now = time.monotonic()
        if now - self._stamped_at >= _OVERFLOW_REPORT_SECONDS:
            self._stamped_at = now

    def say(self) -> None:
        """Say a stamped drop not said yet. Runs on the event loop, where
        logging is safe."""
        if self._stamped_at <= self._said_at:
            return
        self._said_at = self._stamped_at
        logger.warning("The microphone dropped audio it could not capture in time")


@dataclass(frozen=True)
class _CapturedBlock:
    """One microphone block, captured by *captured_at*, while zrb was
    speaking (*is_echo*) or not. A block *follows_gap* when older blocks
    before it were dropped."""

    block: Any
    is_echo: bool
    captured_at: float
    follows_gap: bool = False


class _BlockHandler:
    """Runs each captured block through the `UtteranceCutter`, reports the
    microphone's state and a barge-in, and feeds the utterance's stream."""

    def __init__(
        self,
        np: Any,
        config: DictationConfig,
        reports: "_BlockReports",
        streamer: "_UtteranceStreamer",
    ) -> None:
        self._np = np
        self._config = config
        self._cutter = UtteranceCutter(config)
        self._reports = reports
        self._streamer = streamer

    async def handle(self, captured: _CapturedBlock) -> Utterance | None:
        cutter = self._cutter
        if captured.follows_gap:
            cutter.reset()
        block = captured.block
        # Ignore zrb's voice when barge-in is off; use a higher bar when it is on.
        is_deaf = captured.is_echo and not cutter.is_barge_in_enabled
        level = float(self._np.sqrt(self._np.mean(block**2)))
        finished = cutter.feed(block, level, captured.captured_at, captured.is_echo)
        if finished is None:
            finished = await self._continue(captured.captured_at, is_deaf)
        if finished is None:
            return None
        return await self.to_utterance(finished, is_deaf)

    async def flush(self, ended_at: float) -> Utterance | None:
        """The utterance in progress, for a recording stopped mid-sentence."""
        finished = self._cutter.flush(ended_at)
        if finished is None:
            return None
        return await self.to_utterance(finished, is_deaf=False)

    async def close(self) -> None:
        """The microphone is closing: an utterance still in progress is
        dropped, and so is a barge-in it reported, so what it paused
        resumes."""
        self._reports.abandon()
        await self._streamer.abandon()

    async def _continue(
        self, captured_at: float, is_deaf: bool
    ) -> "tuple[list[Any], float, float] | None":
        """After a block that did not finish an utterance: report it, stream
        it, and end the utterance early if it sounds finished."""
        cutter = self._cutter
        self._reports.update(cutter, is_deaf)
        await self._streamer.update(cutter)
        if not self._streamer.should_end(cutter, self._config):
            return None
        finished = cutter.flush(captured_at)
        if finished is None:
            # A reported barge-in is dropped with an utterance too short to keep.
            self._reports.update(cutter, is_deaf)
        return finished

    async def to_utterance(
        self, finished: "tuple[list[Any], float, float]", is_deaf: bool
    ) -> Utterance:
        """The finished utterance, handed to the caller. A barge-in it
        reported goes with it, never reported dropped: the caller settles it
        once the transcript says whether it was words."""
        self._reports.hand_over()
        self._reports.update(self._cutter, is_deaf)
        stream = await self._streamer.take(finished[0])
        cutter = self._cutter
        return to_utterance(
            self._np,
            finished,
            cutter.is_finished_barge_in,
            stream,
            cutter.is_finished_over_speech,
        )


class _BlockReports:
    """Tells the caller what the microphone is doing (`MicState`), that an
    utterance talked over zrb, and that one reported so was dropped."""

    def __init__(
        self,
        on_state: Callable[[MicState], None] | None,
        on_barge_in: Callable[[], None] | None,
        on_barge_in_dropped: Callable[[], None] | None,
    ) -> None:
        self._on_state = on_state
        self._on_barge_in = on_barge_in
        self._on_barge_in_dropped = on_barge_in_dropped
        self._state: MicState | None = None
        self._is_barge_in_reported = False

    def abandon(self) -> None:
        """Report a barge-in still in progress as dropped."""
        if self._is_barge_in_reported:
            self._is_barge_in_reported = False
            _call(self._on_barge_in_dropped)

    def hand_over(self) -> None:
        """The utterance in progress is being yielded: a barge-in it
        reported is the caller's to settle now, not dropped."""
        self._is_barge_in_reported = False

    def update(self, cutter: UtteranceCutter, is_deaf: bool) -> None:
        """After a block, deaf to zrb's voice (*is_deaf*) or not. An
        utterance that stops being heard without being handed over (too
        short, or cut by zrb's voice) drops its barge-in."""
        if cutter.is_barge_in and not self._is_barge_in_reported:
            self._is_barge_in_reported = True
            _call(self._on_barge_in)
        if not cutter.is_hearing and self._is_barge_in_reported:
            self._is_barge_in_reported = False
            _call(self._on_barge_in_dropped)
        state = _get_mic_state(cutter, is_deaf)
        if self._on_state is not None and state != self._state:
            self._on_state(state)
        self._state = state


class _UtteranceStreamer:
    """Feeds the utterance in progress to a transcription stream, block by
    block, so its transcript is mostly done when it ends. A stream that
    fails is given up on, for this and every later utterance: they are then
    transcribed whole once they end, as a backend without streams does."""

    def __init__(
        self,
        np: Any,
        create_stream: "CreateStream | None",
        on_partial: Callable[[str], None] | None,
        on_partial_over_zrb: Callable[[bool], None] | None,
    ) -> None:
        self._np = np
        self._create_stream = create_stream
        self._on_partial = on_partial
        self._on_partial_over_zrb = on_partial_over_zrb
        self._stream: "AnyTranscriptionStream | None" = None
        self._fed = 0
        # `UtteranceCutter.utterance_count` of the utterance being fed.
        self._utterance = 0

    async def update(self, cutter: UtteranceCutter) -> None:
        """Feed the blocks the utterance gained; abandon a dropped one, or
        one a new utterance replaced (after a gap) before it ended."""
        blocks = cutter.speech_blocks
        if not blocks or cutter.utterance_count != self._utterance:
            await self.abandon()
        if not blocks or self._create_stream is None:
            return
        self._utterance = cutter.utterance_count
        try:
            await self._stream_blocks(blocks, cutter.is_over_speech)
        except Exception as exc:
            await self._give_up(exc)

    def should_end(self, cutter: UtteranceCutter, config: DictationConfig) -> bool:
        """Whether the utterance sounds finished after a short pause."""
        min_silence = config.min_silence or 0
        if self._stream is None or min_silence <= 0 or not cutter.is_hearing:
            return False
        if cutter.quiet_seconds < min_silence:
            return False
        return count_words(self._stream.partial) > 0

    async def take(self, blocks: list[Any]) -> "AnyTranscriptionStream | None":
        """Hand over the stream of an utterance that ended with *blocks*."""
        stream = self._stream
        if stream is not None:
            try:
                await self._feed(blocks)
            except Exception as exc:
                await self._give_up(exc)
                return None
        self._stream, self._fed = None, 0
        return stream

    async def abandon(self) -> None:
        stream, self._stream, self._fed = self._stream, None, 0
        if stream is not None:
            await stream.close()

    async def _stream_blocks(self, blocks: list[Any], is_over_speech: bool) -> None:
        if self._create_stream is None:
            return
        if self._stream is None:
            self._stream = await self._create_stream()
            if self._stream is None:
                # Batch-only backend; do not request another stream.
                self._create_stream = None
                return
        await self._feed(blocks)
        if self._on_partial_over_zrb is not None:
            self._on_partial_over_zrb(is_over_speech)
        if self._on_partial is not None:
            self._on_partial(self._stream.partial)

    async def _give_up(self, exc: Exception) -> None:
        logger.warning(
            f"Streaming transcription failed ({exc}); utterances are "
            "transcribed once they end instead"
        )
        self._create_stream = None
        try:
            await self.abandon()
        except Exception as close_exc:
            logger.warning(f"Closing a transcription stream failed: {close_exc}")

    async def _feed(self, blocks: list[Any]) -> None:
        new_blocks, self._fed = blocks[self._fed :], len(blocks)
        if new_blocks and self._stream is not None:
            await self._stream.feed(to_pcm(self._np, new_blocks))


class _Backlog:
    """Captured blocks waiting to be read, at most *max_blocks* of them
    (``0``: no limit). When the oldest is dropped, the block now first is
    marked as following a gap, so the reader never joins audio across it.

    Touched only from the event loop's thread: the audio callback hands
    blocks over with `call_soon_threadsafe`.
    """

    def __init__(self, max_blocks: int) -> None:
        self._max_blocks = max_blocks
        self._blocks: deque[_CapturedBlock] = deque()
        self._arrived = asyncio.Event()
        self._is_after_gap = False

    def mark_gap(self) -> None:
        """The next block to arrive follows audio that was never captured."""
        self._is_after_gap = True

    def append(self, captured: _CapturedBlock) -> None:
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

    async def get(self, timeout: float) -> _CapturedBlock | None:
        """The oldest block, or ``None`` if none arrives within *timeout*."""
        while not self._blocks:
            self._arrived.clear()
            try:
                await asyncio.wait_for(self._arrived.wait(), timeout=timeout)
            except asyncio.TimeoutError:
                return None
        return self._blocks.popleft()


async def record(
    should_record: Callable[[], bool], config: DictationConfig | None = None
) -> bytes:
    """Everything the default microphone hears while *should_record* holds,
    as 16-bit PCM, pauses included; for a button held down to talk.

    With *config*, its ``device`` is the microphone, and with its echo
    cancellation on, zrb's voice is taken out as `listen` does; without one,
    PortAudio's default microphone records as it is.
    """
    np, sd = import_audio()
    loop = asyncio.get_running_loop()
    blocks: "asyncio.Queue[Any]" = asyncio.Queue()

    def on_audio(indata: Any, frames: int, time_info: Any, status: Any) -> None:
        loop.call_soon_threadsafe(blocks.put_nowait, indata.copy())

    recorded: list[Any] = []
    if config is None:
        stream = await open_microphone(sd, on_audio)
    else:
        stream = await open_microphone(
            sd,
            on_audio,
            device=config.device or None,
            is_echo_cancelled=is_echo_cancel_usable(config),
            blocksize=int(SAMPLE_RATE * get_block_seconds(config)),
        )
    try:
        while should_record():
            try:
                recorded.append(
                    await asyncio.wait_for(blocks.get(), _RECORD_POLL_SECONDS)
                )
            except asyncio.TimeoutError:
                continue
    finally:
        # Off the loop: stopping a stream can block it (see `close_microphone`).
        await close_microphone(stream.close, "the microphone")
    if not recorded:
        return b""
    return to_pcm(np, recorded)


def _call(callback: Callable[[], None] | None) -> None:
    if callback is not None:
        callback()


def _get_mic_state(cutter: UtteranceCutter, is_deaf: bool) -> MicState:
    if is_deaf:
        return MicState.PAUSED
    return MicState.HEARING if cutter.is_hearing else MicState.LISTENING
