"""PCM audio ring-buffer, prebuffering, volume scaling, and underrun accounting.

`PcmAudioBuffer` decouples chunk ingestion and real-time sample filling from
PortAudio stream lifecycle management.
"""

from __future__ import annotations

import logging
import threading
from collections import deque
from collections.abc import Callable
from types import ModuleType
from typing import Any

from zrb.config.config import CFG
from zrb.llm.contracts.util.priority import raise_priority
from zrb.llm.presentation.speech.backend.audio import SpeechAudio

# Volume percentage bounds relative to the backend's rendered level.
MIN_VOLUME = 0
MAX_VOLUME = 200
FULL_VOLUME = 100

# 16-bit signed PCM clipping bounds.
_SAMPLE_MIN = -32768
_SAMPLE_MAX = 32767

# Poll interval for read-ahead backpressure waiting without a notify.
_BUFFER_POLL_SECONDS = 0.005
# Prebuffer wait scales with the cushion so larger cushions are not capped.
_PREBUFFER_WAIT_FLOOR_SECONDS = 1.0
_PREBUFFER_WAIT_FACTOR = 2.0


def clamp_volume(percent: int) -> int:
    """*percent* held inside what zrb speaks at, ``MIN_VOLUME``-``MAX_VOLUME``."""
    return max(MIN_VOLUME, min(MAX_VOLUME, percent))


def prebuffer_wait_seconds(prebuffer_seconds: float) -> float:
    """How long holding playback off for *prebuffer_seconds* of audio is worth:
    twice the cushion, and never under `_PREBUFFER_WAIT_FLOOR_SECONDS`."""
    return max(
        _PREBUFFER_WAIT_FLOOR_SECONDS, prebuffer_seconds * _PREBUFFER_WAIT_FACTOR
    )


class PcmAudioBuffer:
    """Thread-safe PCM buffer bridging a streaming `SpeechAudio` source and a
    real-time output callback."""

    def __init__(
        self,
        audio: SpeechAudio,
        block_frames: int,
        read_ahead: int,
        prebuffer_seconds: float,
        volume: int = FULL_VOLUME,
    ) -> None:
        self._audio = audio
        self._block_frames = max(1, block_frames)
        self._read_ahead = max(1, read_ahead)
        self._prebuffer_seconds = max(0.0, prebuffer_seconds)
        self._prebuffer_wait_seconds = prebuffer_wait_seconds(self._prebuffer_seconds)
        self._volume = clamp_volume(volume)

        self._buffer: deque[bytes] = deque()
        self._buffer_bytes = 0
        self._buffer_changed = threading.Condition()
        self._pending = b""
        self._is_source_done = False

        self._source_error: Exception | None = None
        self._has_played_audio = False
        self._said_end = False
        self._said_end_lock = threading.Lock()
        self._underruns = 0
        # Flagged in the real-time callback and logged off-callback on the
        # playing thread to avoid blocking audio output.
        self._underruns_pending = False
        self._underruns_logged = False

    @property
    def sample_rate(self) -> int:
        return self._audio.sample_rate

    @property
    def block_frames(self) -> int:
        return self._block_frames

    @property
    def underruns(self) -> int:
        """How many blocks could not be filled with audio in time."""
        return self._underruns

    @property
    def has_played_audio(self) -> bool:
        """Whether at least one non-empty audio block was handed to output."""
        return self._has_played_audio

    @property
    def source_error(self) -> Exception | None:
        """The exception that ended source reading early, if any."""
        return self._source_error

    def set_source_error(self, error: Exception | None) -> None:
        """Record or clear the source error observed during playback."""
        self._source_error = error

    def wait_for_prebuffer(self, is_done: Callable[[], bool]) -> None:
        """Wait until the prebuffer cushion is ready, the source ends, playback
        is done, or the prebuffer wait deadline passes."""
        ready = self._get_prebuffer_bytes()
        with self._buffer_changed:
            self._buffer_changed.wait_for(
                lambda: self._buffer_bytes >= ready
                or self._is_source_done
                or is_done(),
                timeout=self._prebuffer_wait_seconds,
            )

    def read_source(self, is_done: Callable[[], bool]) -> None:
        """Stream chunks from the audio source into the ring buffer."""
        raise_priority()
        try:
            for chunk in self._audio.chunks:
                if not self._has_buffer_room(is_done):
                    break
                with self._buffer_changed:
                    self._buffer.append(chunk)
                    self._buffer_bytes += len(chunk)
                    self._buffer_changed.notify_all()
        except Exception as exc:
            if not is_done():
                self._source_error = exc
        finally:
            with self._buffer_changed:
                self._is_source_done = True
                self._buffer_changed.notify_all()

    def fill_block(
        self,
        np: ModuleType,
        out: Any,
        frames: int,
        status: object,
        *,
        is_stopped: bool,
        is_paused: bool,
        on_finished: Callable[[], None],
    ) -> None:
        """Fill *out* with the next *frames* 16-bit PCM samples, or silence.

        Never raises `CallbackStop`: PortAudio stops the stream on its own audio
        thread in response, which deadlocks CoreAudio against the playing
        thread's stop. Instead, invokes *on_finished* so only the playing thread
        stops the stream.
        """
        if is_stopped:
            out.fill(0)
            on_finished()
            self.report_heard(b"")
            return
        if is_paused:
            out.fill(0)
            return
        data, is_source_done, is_buffer_empty = self._take_bytes(frames * 2)
        samples = self._scale_samples(np, data)
        out[: len(samples), 0] = samples
        out[len(samples) :, 0] = 0
        if len(samples):
            self._has_played_audio = True
            self.report_heard(samples.tobytes())
        if self._is_underrun(status, samples.size, frames, is_source_done):
            self._record_underrun()
        if self._is_drained(samples.size, is_source_done, is_buffer_empty):
            on_finished()
            if self._has_played_audio:
                self.report_heard(b"")

    def read_block(
        self,
        np: ModuleType,
        frames: int,
        *,
        is_stopped: bool,
        is_paused: bool,
        on_finished: Callable[[], None],
    ) -> bytes:
        """Return *frames* samples of 16-bit PCM through `fill_block`."""
        out = np.zeros((frames, 1), dtype=np.int16)
        self.fill_block(
            np,
            out,
            frames,
            None,
            is_stopped=is_stopped,
            is_paused=is_paused,
            on_finished=on_finished,
        )
        return out.tobytes()

    def report_heard(self, block: bytes) -> None:
        """Notify `SpeechAudio.on_block` of played samples and once with ``b""``
        at end. Runs on the real-time callback and swallows listener errors."""
        heard = self._audio.on_block
        if heard is None:
            return
        if not block:
            with self._said_end_lock:
                if self._said_end:
                    return
                self._said_end = True
        elif self._said_end:
            return
        try:
            heard(block)
        except Exception:  # a listener's bug must not silence the voice
            pass

    def log_pending_underruns(self, log: logging.Logger) -> None:
        """Log the first underrun batch on the playing thread, off-callback."""
        if not self._underruns_pending:
            return
        self._underruns_pending = False
        if self._underruns_logged:
            return
        self._underruns_logged = True
        log.warning(
            f"Speech stuttered: {self._underruns} block(s) of audio were not "
            "standing by in time (the audio arrives slowly, or the machine "
            f"cannot fill a block of {self._block_frames} frames from one "
            "callback to the next; "
            f"{CFG.ENV_PREFIX}_LLM_SPEECH_PLAYER_PREBUFFER_SECONDS starts each "
            "sentence on more audio, and "
            f"{CFG.ENV_PREFIX}_LLM_SPEECH_PLAYER_BLOCK_FRAMES makes the block "
            "longer to wait for)"
        )

    def close_source(self) -> None:
        """Close the audio source and wake any prebuffer or reader waiters."""
        self._audio.close()
        with self._buffer_changed:
            self._buffer_changed.notify_all()

    def _get_prebuffer_bytes(self) -> int:
        # At least one byte so a zero cushion still waits for the first audio.
        return max(1, int(self._audio.sample_rate * self._prebuffer_seconds) * 2)

    def _has_buffer_room(self, is_done: Callable[[], bool]) -> bool:
        # Fill up to the byte cushion first so small chunks are not capped by
        # `_read_ahead` before prebuffering finishes.
        cushion = self._get_prebuffer_bytes()
        with self._buffer_changed:
            while (
                len(self._buffer) >= self._read_ahead
                and self._buffer_bytes >= cushion
                and not is_done()
            ):
                self._buffer_changed.wait(_BUFFER_POLL_SECONDS)
            return not is_done()

    def _take_bytes(self, wanted: int) -> tuple[bytes, bool, bool]:
        with self._buffer_changed:
            while len(self._pending) < wanted and self._buffer:
                chunk = self._buffer.popleft()
                self._buffer_bytes -= len(chunk)
                self._pending += chunk
                self._buffer_changed.notify_all()
            data, self._pending = self._pending[:wanted], self._pending[wanted:]
            return data, self._is_source_done, not self._buffer

    def _scale_samples(self, np: ModuleType, data: bytes) -> Any:
        samples = np.frombuffer(data, np.int16)
        if self._volume != FULL_VOLUME:
            # Integer scaling keeps FULL_VOLUME bit-identical and clips loud
            # samples instead of wrapping their sign.
            scaled = samples.astype(np.int32) * self._volume // FULL_VOLUME
            np.clip(scaled, _SAMPLE_MIN, _SAMPLE_MAX, out=scaled)
            return scaled.astype(np.int16)
        return samples

    def _is_underrun(
        self, status: object, sample_count: int, frames: int, is_source_done: bool
    ) -> bool:
        return bool(getattr(status, "output_underflow", False)) or (
            sample_count < frames and not is_source_done
        )

    def _is_drained(
        self, sample_count: int, is_source_done: bool, is_buffer_empty: bool
    ) -> bool:
        return not sample_count and is_source_done and is_buffer_empty

    def _record_underrun(self) -> None:
        self._underruns += 1
        self._underruns_pending = True
