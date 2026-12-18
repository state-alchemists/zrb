"""Pure audio utterance segmentation (`UtteranceCutter`) and block helpers."""

from __future__ import annotations

from collections import deque
from enum import Enum
from typing import TYPE_CHECKING, Any, NamedTuple

from zrb.config.config import CFG
from zrb.llm.presentation.dictation.config import DictationConfig

if TYPE_CHECKING:
    from zrb.llm.presentation.dictation.backend.any_transcription_stream import (
        AnyTranscriptionStream,
    )

# Window and minimum sample count for measuring zrb's voice level.
_VOICE_LEVEL_SECONDS = 3.0
_VOICE_LEVEL_MIN_SECONDS = 0.5
# Window and minimum sample count for measuring the room's noise floor.
_NOISE_FLOOR_SECONDS = 3.0
_NOISE_FLOOR_MIN_SECONDS = 0.5


class Utterance(NamedTuple):
    """One utterance: 16-bit PCM, when its speech started and ended
    (`time.monotonic()`), whether it talked over zrb long enough to pause it
    (barge-in), the stream transcribing it, if any, and whether any of it
    was said over zrb's voice at all (a short "stop" is, without pausing;
    a barge-in always is)."""

    audio: bytes
    started_at: float
    ended_at: float
    is_barge_in: bool = False
    # Transcribing it since it started, when the backend streams.
    stream: "AnyTranscriptionStream | None" = None
    is_over_speech: bool = False


class MicState(Enum):
    """What the microphone is doing, as `listen` reports it."""

    LISTENING = "listening"
    HEARING = "hearing"  # speech in progress
    PAUSED = "paused"  # zrb is speaking, or just was


class UtteranceCutter:
    """Groups audio blocks into utterances.

    A block is loud when its level reaches ``threshold``, raised to
    ``noise_margin`` times the quietest the room was heard at over the last
    ``_NOISE_FLOOR_SECONDS``, so a conversation going on around the microphone
    does not open a turn of its own. That measure follows the room rather than
    the utterance: a room with no quiet moment in it is measured at its own
    level, which is what raises the bar over the noise, and a floor is never
    measured from the blocks zrb's own voice came back on. Speech starts at the
    first loud block, keeping ``pre_roll`` seconds from before it, and ends
    after ``silence`` quiet seconds (at least one block) or ``max_utterance`` in
    all (``0``: no limit). Speech shorter than ``min_speech``, from its first
    loud block to its last, is dropped as a cough or a click. While zrb is
    speaking, blocks are ignored. A negative duration counts as ``0``.

    With ``barge_in_enabled``, blocks captured while zrb speaks are heard
    too, against a higher bar: the microphone hears zrb's own voice there, so a
    block is loud only at ``barge_in_margin`` times the typical level zrb's
    voice reaches it (the median over its last few seconds, robust to the user
    talking over it for a moment, and not counting an utterance once it is a
    barge-in, when zrb is paused), and never below ``threshold``. Until that is
    measured the bar is ``barge_in_margin`` times ``threshold``. It follows the
    volume and the room, and stays at ``threshold`` on headphones, where the
    microphone hears no zrb. An utterance with ``barge_in_min_speech`` of loud
    blocks over zrb `is_barge_in`; once `feed` or `flush` returns it,
    `is_finished_barge_in` says so, and `is_finished_over_speech` whether any of
    it was loud over zrb.
    """

    def __init__(self, config: DictationConfig) -> None:
        self._config = config
        self._block_seconds = get_block_seconds(config)
        self._pre_roll: deque[Any] = deque(maxlen=self._to_blocks(config.pre_roll))
        self._speech: list[Any] = []
        self._pre_roll_blocks = 0
        self._silent_blocks = 0
        self._started_at = 0.0
        self._is_barge_in_enabled = config.is_barge_in_enabled
        self._barge_in_blocks = max(1, self._to_blocks(config.barge_in_min_speech))
        self._loud_echo_blocks = 0
        self._is_finished_barge_in = False
        self._is_finished_over_speech = False
        self._utterance_count = 0
        self._voice_levels: deque[float] = deque(
            maxlen=max(1, self._to_blocks(_VOICE_LEVEL_SECONDS))
        )
        self._voice_level_blocks = max(1, self._to_blocks(_VOICE_LEVEL_MIN_SECONDS))
        # The room's background: the quiet blocks heard while zrb was silent,
        # which the bar under ordinary speech is measured from.
        self._background_levels: deque[float] = deque(
            maxlen=max(1, self._to_blocks(_NOISE_FLOOR_SECONDS))
        )
        self._noise_floor_blocks = max(1, self._to_blocks(_NOISE_FLOOR_MIN_SECONDS))
        self._utterance_bar = 0.0

    @property
    def is_barge_in_enabled(self) -> bool:
        """Whether blocks are heard while zrb speaks."""
        return self._is_barge_in_enabled

    @property
    def is_barge_in(self) -> bool:
        """Whether the utterance in progress has talked over zrb for long
        enough to interrupt it. False between utterances."""
        return self._loud_echo_blocks >= self._barge_in_blocks

    @property
    def is_finished_barge_in(self) -> bool:
        """Whether the utterance `feed` or `flush` last returned was a
        barge-in."""
        return self._is_finished_barge_in

    @property
    def is_finished_over_speech(self) -> bool:
        """Whether the utterance `feed` or `flush` last returned was loud
        over zrb's voice at all, even too briefly to be a barge-in."""
        return self._is_finished_over_speech

    @property
    def is_over_speech(self) -> bool:
        """Whether the utterance in progress is loud over zrb's voice."""
        return self._loud_echo_blocks > 0

    def feed(
        self, block: Any, level: float, captured_at: float, is_echo: bool
    ) -> "tuple[list[Any], float, float] | None":
        """Add one block, captured by *captured_at*; return ``(blocks,
        started_at, ended_at)`` when it finishes an utterance. A block
        captured while zrb spoke (*is_echo*) is ignored with barge-in off,
        and held to the bar over zrb's voice with it on."""
        if is_echo and not self._is_barge_in_enabled:
            self.reset()
            return None
        is_over_zrb = is_echo
        # An utterance keeps the bar it started with: the user's own voice,
        # measured as zrb's while they talk over it, must not cut them off.
        bar = self._utterance_bar if self._speech else self._get_bar(is_over_zrb)
        loud = level >= bar
        # Measure zrb's level only over it and the room's level only while silent;
        # after a barge-in, zrb is paused, so later blocks are the user's voice.
        if is_over_zrb and not self.is_barge_in:
            self._voice_levels.append(level)
        if not is_over_zrb:
            self._background_levels.append(level)
        if not self._speech:
            if not loud:
                self._pre_roll.append(block)
                return None
            self._loud_echo_blocks = int(is_over_zrb)
            self._utterance_bar = bar
            self._utterance_count += 1
            self._speech = [*self._pre_roll, block]
            self._pre_roll_blocks = len(self._pre_roll)
            # The block's first sample, heard one block before it arrived.
            self._started_at = captured_at - self._block_seconds
            self._pre_roll.clear()
            return None
        return self._continue_speech(block, loud, captured_at, is_over_zrb)

    @property
    def is_hearing(self) -> bool:
        """Whether an utterance is in progress."""
        return bool(self._speech)

    @property
    def utterance_count(self) -> int:
        """How many utterances have started: tells the one in progress from
        the one before it."""
        return self._utterance_count

    @property
    def speech_blocks(self) -> list[Any]:
        """The blocks of the utterance in progress, pre-roll included."""
        return self._speech

    @property
    def quiet_seconds(self) -> float:
        """How long the utterance in progress has been quiet."""
        return self._silent_blocks * self._block_seconds

    def flush(self, ended_at: float) -> "tuple[list[Any], float, float] | None":
        """The utterance in progress, as `feed` would return it, if it holds
        enough speech; for a recording stopped mid-sentence."""
        return self._finish(ended_at)

    def reset(self) -> None:
        """Forget the utterance in progress, its barge-in count, and the
        pre-roll. The room's floor is kept: it describes the room, not the
        utterance, and clearing it would throw away what a loud room taught
        at the end of every utterance in it."""
        self._speech, self._silent_blocks = [], 0
        self._loud_echo_blocks = 0
        self._pre_roll.clear()

    def _get_bar(self, is_over_zrb: bool) -> float:
        """The bar a block must reach: over zrb, ``barge_in_margin`` times what
        its voice reaches the microphone; otherwise the room's own floor."""
        threshold = self._config.threshold or 0
        if not is_over_zrb:
            return max(threshold, self._get_noise_bar())
        margin = self._config.barge_in_margin or 1
        levels = sorted(self._voice_levels)
        if len(levels) < self._voice_level_blocks:
            return margin * threshold
        return max(threshold, margin * levels[len(levels) // 2])

    def _get_noise_bar(self) -> float:
        """The bar the room's background puts under ordinary speech:
        ``noise_margin`` times its quietest recent level, or ``0`` before
        enough of it has been heard and with ``noise_margin`` of 0 or less.

        The quietest block, not the typical one: a low estimate can only
        lower the bar, so the user's own speech in the window cannot cut off
        what they say next, where a median or a high percentile could. A block
        that heard nothing at all is not the room being quiet — a dropped
        buffer reads ``0`` — and is left out of the measure, since a single one
        would put the floor at ``0`` and hand the whole window back to
        ``threshold``."""
        margin = self._config.noise_margin or 0
        if margin <= 0:
            return 0.0
        heard = [level for level in self._background_levels if level > 0]
        if len(heard) < self._noise_floor_blocks:
            return 0.0
        return margin * min(heard)

    def _continue_speech(
        self, block: Any, loud: bool, captured_at: float, is_echo: bool
    ) -> "tuple[list[Any], float, float] | None":
        """Add *block* to the utterance in progress, returning it if the
        block ends it."""
        self._speech.append(block)
        self._silent_blocks = 0 if loud else self._silent_blocks + 1
        if loud and is_echo:
            self._loud_echo_blocks += 1
        config = self._config
        max_blocks = self._to_blocks(config.max_utterance)
        is_too_long = bool(max_blocks) and len(self._speech) >= max_blocks
        # At least one quiet block, or speech would end at its next block.
        silence_blocks = max(1, self._to_blocks(config.silence))
        if self._silent_blocks < silence_blocks and not is_too_long:
            return None
        return self._finish(captured_at)

    def _finish(self, ended_at: float) -> "tuple[list[Any], float, float] | None":
        """End the utterance in progress, returning it if it holds enough
        speech. Its barge-in status is kept for `is_finished_barge_in`
        before the reset clears it."""
        blocks, spoken_blocks = self._speech, self._count_spoken_blocks()
        is_barge_in = self.is_barge_in
        is_over_speech = self._loud_echo_blocks > 0
        self._is_finished_barge_in = False
        self._is_finished_over_speech = False
        self.reset()
        if not blocks or spoken_blocks < self._to_blocks(self._config.min_speech):
            return None
        self._is_finished_barge_in = is_barge_in
        self._is_finished_over_speech = is_over_speech
        return blocks, self._started_at, ended_at

    def _count_spoken_blocks(self) -> int:
        """From the first loud block to the last: pre-roll and trailing
        silence are not speech."""
        return len(self._speech) - self._pre_roll_blocks - self._silent_blocks

    def _to_blocks(self, seconds: float | None) -> int:
        return to_blocks(seconds, self._block_seconds)


def get_block_seconds(config: DictationConfig) -> float:
    """``config.block_duration``, the seconds in each microphone block;
    unset, `CFG.LLM_DICTATION_BLOCK_DURATION`."""
    seconds = config.block_duration
    if seconds is None:
        seconds = CFG.LLM_DICTATION_BLOCK_DURATION
    if seconds is None or seconds <= 0:
        raise ValueError(
            f"block_duration must be a positive number of seconds, got {seconds!r}; "
            f"set {CFG.ENV_PREFIX}_LLM_DICTATION_BLOCK_DURATION (default 0.1)."
        )
    return seconds


def to_blocks(seconds: float | None, block_seconds: float) -> int:
    """*seconds* as whole blocks of *block_seconds*; none or negative is 0."""
    return max(0, round((seconds or 0) / block_seconds))


def to_utterance(
    np: Any,
    finished: "tuple[list[Any], float, float]",
    is_barge_in: bool = False,
    stream: "AnyTranscriptionStream | None" = None,
    is_over_speech: bool = False,
) -> Utterance:
    speech, started_at, ended_at = finished
    return Utterance(
        to_pcm(np, speech),
        started_at,
        ended_at,
        is_barge_in,
        stream,
        is_over_speech or is_barge_in,
    )


def to_pcm(np: Any, blocks: list[Any]) -> bytes:
    return (np.concatenate(blocks, axis=0) * 32767).astype(np.int16).tobytes()
