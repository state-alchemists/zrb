"""What `listen` does with each captured block: cut it into utterances, tell the
caller what the microphone is doing, and feed the utterance in progress to a
transcription stream.

`listen_capture.py` is where the blocks come from.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from types import ModuleType
from typing import TYPE_CHECKING

from zrb.llm.presentation.dictation.config import DictationConfig
from zrb.llm.presentation.dictation.cutter import (
    MicState,
    Utterance,
    UtteranceCutter,
    to_pcm,
    to_utterance,
)
from zrb.llm.presentation.dictation.listen_capture import CapturedBlock
from zrb.llm.presentation.dictation.words import count_words

if TYPE_CHECKING:
    # Annotation-only to avoid importing the backend barrel and its audio
    # dependencies into the capture modules.
    from zrb.llm.presentation.dictation.backend.any_transcription_stream import (
        AnyTranscriptionStream,
    )

logger = logging.getLogger(__name__)

CreateStream = Callable[[], Awaitable["AnyTranscriptionStream | None"]]


class BlockHandler:
    """Runs each captured block through the `UtteranceCutter`, reports the
    microphone's state and a barge-in, and feeds the utterance's stream."""

    def __init__(
        self,
        np: ModuleType,
        config: DictationConfig,
        reports: "BlockReports",
        streamer: "UtteranceStreamer",
    ) -> None:
        self._np = np
        self._config = config
        self._cutter = UtteranceCutter(config)
        self._reports = reports
        self._streamer = streamer

    async def handle(self, captured: CapturedBlock) -> Utterance | None:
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
        return await self._to_utterance(finished, is_deaf)

    async def flush(self, ended_at: float) -> Utterance | None:
        """The utterance in progress, for a recording stopped mid-sentence."""
        finished = self._cutter.flush(ended_at)
        if finished is None:
            return None
        return await self._to_utterance(finished, is_deaf=False)

    async def close(self) -> None:
        """The microphone is closing: an utterance still in progress is
        dropped, and so is a barge-in it reported, so what it paused
        resumes."""
        self._reports.abandon()
        await self._streamer.abandon()

    async def _continue(
        self, captured_at: float, is_deaf: bool
    ) -> "tuple[list[object], float, float] | None":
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

    async def _to_utterance(
        self, finished: "tuple[list[object], float, float]", is_deaf: bool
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


class BlockReports:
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
            _call_if_set(self._on_barge_in_dropped)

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
            _call_if_set(self._on_barge_in)
        if not cutter.is_hearing and self._is_barge_in_reported:
            self._is_barge_in_reported = False
            _call_if_set(self._on_barge_in_dropped)
        state = _get_mic_state(cutter, is_deaf)
        if self._on_state is not None and state != self._state:
            self._on_state(state)
        self._state = state


class UtteranceStreamer:
    """Feeds the utterance in progress to a transcription stream, block by
    block, so its transcript is mostly done when it ends. A stream that
    fails is given up on, for this and every later utterance: they are then
    transcribed whole once they end, as a backend without streams does."""

    def __init__(
        self,
        np: ModuleType,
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

    async def take(self, blocks: list[object]) -> "AnyTranscriptionStream | None":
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

    async def _stream_blocks(self, blocks: list[object], is_over_speech: bool) -> None:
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

    async def _feed(self, blocks: list[object]) -> None:
        new_blocks, self._fed = blocks[self._fed :], len(blocks)
        if new_blocks and self._stream is not None:
            await self._stream.feed(to_pcm(self._np, new_blocks))


def _call_if_set(callback: Callable[[], None] | None) -> None:
    if callback is not None:
        callback()


def _get_mic_state(cutter: UtteranceCutter, is_deaf: bool) -> MicState:
    if is_deaf:
        return MicState.PAUSED
    return MicState.HEARING if cutter.is_hearing else MicState.LISTENING
