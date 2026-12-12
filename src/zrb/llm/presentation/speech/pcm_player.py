"""Playing speech in zrb's own process, through sounddevice.

A `PcmUtterance` plays `SpeechAudio` through an output stream instead of a
player program, so playback can pause and resume: a cough heard over zrb
only stalls it for a moment.

It needs sounddevice and numpy (the zrb[voice] extra); `is_available` says
whether they import, and speech falls back to player programs when not.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from types import ModuleType
from typing import TYPE_CHECKING, Any

from zrb.config.config import CFG
from zrb.llm.presentation.page_transport import get_page_transport
from zrb.llm.presentation.speech import portaudio_lifecycle
from zrb.llm.presentation.speech.backend.audio import SpeechAudio
from zrb.llm.presentation.speech.backend.utterance import Utterance
from zrb.llm.presentation.speech.pcm_buffer import (  # noqa: F401 -- re-exported
    FULL_VOLUME,
    MAX_VOLUME,
    MIN_VOLUME,
    PcmAudioBuffer,
    clamp_volume,
    prebuffer_wait_seconds,
)
from zrb.llm.presentation.speech.portaudio_lifecycle import (  # noqa: F401 -- re-exported
    guard_exit_handler,
    has_open_streams,
    is_available,
    is_device_wedged,
    wait_for_streams_to_close,
)

if TYPE_CHECKING:
    from zrb.llm.presentation.any_page_transport import AnyPageTransport
    from zrb.llm.presentation.speech.any_output_stream import AnyOutputStream

# Deadlines for bounding PortAudio open/stop calls against CoreAudio deadlocks.
STREAM_STOP_TIMEOUT_SECONDS = 2.0
STREAM_OPEN_TIMEOUT_SECONDS = 3.0

_READER_JOIN_SECONDS = 1.0
_TIMEOUT_POLL_SECONDS = 0.02

logger = logging.getLogger(__name__)


class PcmUtterance(Utterance):
    """`SpeechAudio` played through a sounddevice output stream, in blocks of
    *block_frames* samples, reading *read_ahead* chunks ahead of playback and
    starting on *prebuffer_seconds* of audio; each left ``None``,
    `CFG.LLM_SPEECH_PLAYER_BLOCK_FRAMES`,
    `CFG.LLM_SPEECH_PLAYER_READ_AHEAD` and
    `CFG.LLM_SPEECH_PLAYER_PREBUFFER_SECONDS`.

    When the output device cannot be opened, or audio fails before any of it
    plays, *fallback* makes the same speech for a player program instead;
    without one, a device error is raised and a source error logged.
    *on_device_error* receives open/stream failures instead of logging them
    directly. *device_is_resting* is checked just before opening so a resting
    device uses *fallback* or forces PortAudio to rescan devices.

    *volume* is a percentage of the audio's level (0-200), fixed when the
    utterance is created. *prebuffer_seconds* is how much audio stands by before
    the stream starts. The play timeout counts playing time only: paused time
    does not use it up.
    """

    def __init__(
        self,
        audio: SpeechAudio,
        block_frames: int | None = None,
        read_ahead: int | None = None,
        fallback: Callable[[], Utterance] | None = None,
        on_device_error: Callable[[Exception], None] | None = None,
        device_is_resting: Callable[[], bool] | None = None,
        volume: int = FULL_VOLUME,
        prebuffer_seconds: float | None = None,
    ):
        super().__init__([])
        self._fallback = fallback
        self._on_device_error = on_device_error
        self._resting_device_check = device_is_resting
        # Route is fixed at creation so an utterance keeps one speaker.
        self._transport = get_page_transport()
        self._fallback_lock = threading.Lock()
        self._fallback_playing: Utterance | None = None
        # Once opened, later errors are not retried through fallback.
        self._has_opened = False
        # Ends source reading on device failure without marking `is_stopped`.
        self._is_abandoned = False
        self._is_paused = False
        self._finished = threading.Event()
        if block_frames is None:
            block_frames = CFG.LLM_SPEECH_PLAYER_BLOCK_FRAMES
        if read_ahead is None:
            read_ahead = CFG.LLM_SPEECH_PLAYER_READ_AHEAD
        if prebuffer_seconds is None:
            prebuffer_seconds = CFG.LLM_SPEECH_PLAYER_PREBUFFER_SECONDS
        self._audio_buffer = PcmAudioBuffer(
            audio=audio,
            block_frames=block_frames,
            read_ahead=read_ahead,
            prebuffer_seconds=prebuffer_seconds,
            volume=volume,
        )

    @property
    def is_paused(self) -> bool:
        return self._is_paused

    @property
    def underruns(self) -> int:
        """How many blocks this playback could not fill with audio in time."""
        return self._audio_buffer.underruns

    @property
    def is_pausable(self) -> bool:
        """True, unless a player program took over (the fallback)."""
        return self._fallback_playing is None

    def pause(self) -> None:
        """Hold playback where it is; silence until `resume`. A player program
        playing the fallback cannot hold, so it is stopped, and a fallback
        not yet started is not played."""
        with self._fallback_lock:
            self._is_paused = True
            fallback_playing = self._fallback_playing
        if fallback_playing is not None:
            fallback_playing.stop()

    def resume(self) -> None:
        self._is_paused = False

    def play(self, timeout: float | None) -> None:
        """Play to the end, or until *timeout* seconds or `stop`; through
        the fallback when the device cannot be opened, or rests."""
        if self.is_stopped:
            self._audio_buffer.report_heard(b"")
            return
        fallback = self._fallback
        if fallback is not None and (self._is_device_resting() or is_device_wedged()):
            self._play_fallback(fallback, timeout)
            return
        try:
            self._play_in_process(timeout)
        except Exception as exc:
            self._report_device_error(
                exc,
                (
                    "Could not reach the face server's speaker"
                    if self._transport is not None
                    else "Could not open the audio device to play speech in process"
                ),
            )
            if self._has_opened or self._fallback is None or self.is_stopped:
                raise
            self._play_fallback(self._fallback, timeout)
            return
        self._handle_source_error(timeout)

    def stop(self) -> None:
        super().stop()
        self._finished.set()
        self._audio_buffer.close_source()
        with self._fallback_lock:
            fallback_playing = self._fallback_playing
        if fallback_playing is not None:
            fallback_playing.stop()

    def cleanup(self) -> None:
        self._audio_buffer.close_source()

    def _play_in_process(self, timeout: float | None) -> None:
        reader = threading.Thread(
            target=self._audio_buffer.read_source,
            args=(self._is_done,),
            daemon=True,
        )
        is_played = False
        try:
            stream = portaudio_lifecycle.open_stream_with_timeout(
                self._open_stream, STREAM_OPEN_TIMEOUT_SECONDS
            )
            try:
                # Start reading only once a stream exists so a failed open does
                # not leave a download running.
                reader.start()
            except BaseException:
                portaudio_lifecycle.close_unplayed_stream(stream.close)
                raise
            self._play_stream(stream, timeout)
            is_played = True
        finally:
            self._finished.set()
            # Announce end only after playback or stop; a failed open hands off
            # to the fallback instead.
            if self._audio_buffer.has_played_audio or self.is_stopped:
                self._audio_buffer.report_heard(b"")
            if not is_played:
                self._is_abandoned = True
                self._audio_buffer.close_source()
            if reader.is_alive():
                reader.join(_READER_JOIN_SECONDS)

    def _play_stream(self, stream: AnyOutputStream, timeout: float | None) -> None:
        self._audio_buffer.wait_for_prebuffer(self._is_done)
        try:
            if self._is_done():
                portaudio_lifecycle.close_unplayed_stream(stream.close)
                return
            stream.start()
        except BaseException:
            portaudio_lifecycle.close_unplayed_stream(stream.close)
            raise
        try:
            self._has_opened = True
            self.report_started()
            if not self._is_finished_in_time(timeout, stream):
                self.stop()
            self._audio_buffer.log_pending_underruns(logger)
        finally:
            self._stop_stream(stream)

    def _open_stream(self) -> AnyOutputStream:
        if self._transport is not None:
            return self._create_page_stream(self._transport)
        np, sd = portaudio_lifecycle.import_audio()
        is_resting = self._is_device_resting()
        if is_resting:
            portaudio_lifecycle.reinitialize_portaudio(sd)
        else:
            portaudio_lifecycle.sync_default_output(sd)
        try:
            return self._create_device_stream(np, sd)
        except Exception:
            if is_resting:
                raise
        portaudio_lifecycle.reinitialize_portaudio(sd)
        return self._create_device_stream(np, sd)

    def _create_device_stream(self, np: ModuleType, sd: Any) -> AnyOutputStream:
        # Count as open before construction so atexit waits for any constructed
        # PortAudio stream.
        portaudio_lifecycle.record_stream_opened()
        try:
            return sd.OutputStream(
                samplerate=self._audio_buffer.sample_rate,
                channels=1,
                dtype="int16",
                blocksize=self._audio_buffer.block_frames,
                callback=lambda out, frames, info, status: (
                    self._audio_buffer.fill_block(
                        np,
                        out,
                        frames,
                        status,
                        is_stopped=self.is_stopped,
                        is_paused=self._is_paused,
                        on_finished=self._finished.set,
                    )
                ),
                finished_callback=self._finished.set,
            )
        except BaseException:
            portaudio_lifecycle.record_stream_closed()
            raise

    def _create_page_stream(self, transport: AnyPageTransport) -> AnyOutputStream:
        np = portaudio_lifecycle.import_numpy()
        # Counted like a device stream because every teardown path decrements
        # the open-stream counter.
        portaudio_lifecycle.record_stream_opened()
        try:
            return transport.open_speaker(
                sample_rate=self._audio_buffer.sample_rate,
                block_frames=self._audio_buffer.block_frames,
                read=lambda frames: self._audio_buffer.read_block(
                    np,
                    frames,
                    is_stopped=self.is_stopped,
                    is_paused=self._is_paused,
                    on_finished=self._finished.set,
                ),
            )
        except BaseException:
            portaudio_lifecycle.record_stream_closed()
            raise

    def _stop_stream(self, stream: AnyOutputStream) -> None:
        def notify_timeout(error: TimeoutError) -> None:
            if self._on_device_error is not None:
                self._on_device_error(error)

        portaudio_lifecycle.stop_stream_with_timeout(
            stream.stop,
            stream.close,
            STREAM_STOP_TIMEOUT_SECONDS,
            on_timeout=notify_timeout,
        )

    def _is_finished_in_time(self, timeout: float | None, stream: object) -> bool:
        played = 0.0
        last = time.monotonic()
        while not self._finished.wait(_TIMEOUT_POLL_SECONDS):
            self._audio_buffer.log_pending_underruns(logger)
            now = time.monotonic()
            if not self._is_paused:
                played += now - last
            last = now
            if timeout is not None and played >= timeout:
                return False
            if not getattr(stream, "active", False):
                self._handle_lost_device()
                self._finished.set()
        # PortAudio can stop a stream whose device disappeared and fire
        # `finished_callback` before the loop observes `stream.active == False`.
        if not self.is_stopped and not getattr(stream, "active", False):
            self._handle_lost_device()
        return True

    def _handle_lost_device(self) -> None:
        if self._is_abandoned:
            return
        error = RuntimeError(
            "the output stream stopped on its own (the face server may have "
            "gone away)"
            if self._transport is not None
            else "the output stream stopped playing on its own (the audio "
            "device may have been unplugged or changed)"
        )
        self._report_device_error(error, "Speech was cut off")
        self._is_abandoned = True
        self._audio_buffer.close_source()
        self._audio_buffer.set_source_error(
            None
            if self._audio_buffer.has_played_audio or self._fallback is None
            else error
        )

    def _handle_source_error(self, timeout: float | None) -> None:
        error = self._audio_buffer.source_error
        if error is None or self.is_stopped:
            return
        if not self._audio_buffer.has_played_audio and self._fallback is not None:
            logger.warning(
                f"Speech audio failed before any of it played ({error}); a "
                "player program plays it instead"
            )
            self._play_fallback(self._fallback, timeout)
            return
        logger.warning(f"Speech was cut off: its audio stopped arriving ({error})")

    def _play_fallback(
        self, fallback: Callable[[], Utterance], timeout: float | None
    ) -> None:
        utterance = fallback()
        utterance.set_on_start(self.report_started)
        with self._fallback_lock:
            self._fallback_playing = utterance
            # A player program cannot pause, so a paused fallback is skipped.
            is_held = self.is_stopped or self._is_paused
        try:
            if not is_held:
                utterance.play(timeout)
        finally:
            with self._fallback_lock:
                if self._fallback_playing is utterance:
                    self._fallback_playing = None
            utterance.cleanup()

    def _report_device_error(self, exc: Exception, log_message: str) -> None:
        if self._on_device_error is not None:
            self._on_device_error(exc)
        else:
            logger.warning(f"{log_message}: {exc}")

    def _is_device_resting(self) -> bool:
        is_resting = self._resting_device_check
        return is_resting is not None and is_resting()

    def _is_done(self) -> bool:
        return self.is_stopped or self._is_abandoned
