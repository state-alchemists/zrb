"""Play speech on background threads, one voice at a time."""

from __future__ import annotations

import atexit
import logging
import queue
import threading
import time
from collections.abc import Callable

from zrb.config.config import CFG
from zrb.llm.contracts.shared.ambient_state import current_speech_voice
from zrb.llm.presentation.page_transport import is_page_voice_selected
from zrb.llm.presentation.speech.backend.any_speech_backend import AnySpeechBackend
from zrb.llm.presentation.speech.backend.builtin import get_speech_backend
from zrb.llm.presentation.speech.backend.utterance import Utterance
from zrb.llm.presentation.speech.backend_pool import SpeechBackendPool, spoken_excerpt
from zrb.llm.presentation.speech.config import SpeechConfig
from zrb.llm.presentation.speech.pcm_player import (
    FULL_VOLUME,
    PcmUtterance,
    clamp_volume,
    guard_exit_handler,
)
from zrb.llm.presentation.speech.pcm_player import (
    is_available as is_in_process_available,
)
from zrb.llm.presentation.speech.pcm_player import (
    is_device_wedged,
    wait_for_streams_to_close,
)
from zrb.llm.presentation.speech.playback_lock import (  # noqa: F401 -- re-exported
    is_speaking,
    play,
    register_lock_file,
    unregister_lock_file,
)

logger = logging.getLogger(__name__)

_STALE_POLL_SECONDS = 0.1
_PLAYERS = ("auto", "command")
_DEVICE_RETRY_SECONDS = 3.0
_STREAM_CLOSE_WAIT_SECONDS = 2.0
# How long closing waits for the speech thread to let the backends go. A local
# service is mid-teardown on that daemon thread, and a process that exits under
# it leaves the service's tasks pending on a loop that never runs again.
BACKEND_RELEASE_WAIT_SECONDS = 5.0
IsStale = Callable[[], bool] | None
_QueuedSpeech = tuple["str | Callable[[], str]", IsStale, int, str, bool]
_ReadySpeech = tuple["Utterance", IsStale, int, bool]


class Speaker:
    """Speak queued text in order on background threads."""

    def __init__(self, config: SpeechConfig) -> None:
        self._config = config
        self._player_mode = _resolve_player(config.player)
        self._device_failed_at: float | None = None
        self._has_said_device_failed = False
        self._lock_file = config.lock_file or ""
        self._lock_file_held = bool(self._lock_file)
        if self._lock_file_held:
            register_lock_file(self._lock_file)
        self._queue: "queue.Queue[_QueuedSpeech | None]" = queue.Queue()
        self._ready: "queue.Queue[_ReadySpeech | None]" = queue.Queue(maxsize=1)
        self._player_finished = threading.Event()
        self._worker: threading.Thread | None = None
        self._player: threading.Thread | None = None
        self._lock = threading.Lock()
        self._playing: Utterance | None = None
        self._is_paused = False
        self._unpaused = threading.Condition(self._lock)
        self._is_closed = False
        self._is_cut_off = False
        self._generation = 0
        self.is_enabled = True
        self._volume = clamp_volume(
            FULL_VOLUME if config.volume is None else config.volume
        )
        self._played_in_process: bool | None = None
        self._pool = SpeechBackendPool(
            config,
            create_backend=lambda backend, cfg: get_speech_backend(backend, cfg),
            can_play_in_process=self._can_play_in_process,
            is_closed=self._is_speaker_closed,
            logger=logger,
        )

    @property
    def volume(self) -> int:
        """The level sentences are made at, as a percentage of the speech's own."""
        return self._volume

    def set_volume(self, percent: int) -> None:
        """Change the level for sentences made from now on."""
        self._volume = clamp_volume(percent)

    @property
    def is_playing_in_process(self) -> bool:
        """Whether zrb plays the audio itself, which is what a volume applies to."""
        if not self._can_play_in_process():
            return False
        return self._played_in_process is not False

    def say(
        self,
        text: str,
        is_stale: "IsStale" = None,
        voice: str = "",
        cut_when_stale: bool = True,
    ) -> None:
        """Queue *text* unless it is blank, disabled, or stale, to be said in
        *voice* (empty: the configured one)."""
        if text.strip():
            self._enqueue(text, is_stale, voice, cut_when_stale)

    def say_later(self, produce: "Callable[[], str]") -> None:
        """Queue text produced on the speaker's thread."""
        self._enqueue(produce)

    def clear(self) -> None:
        """Drop queued and currently synthesized speech."""
        with self._lock:
            self._generation += 1
            self._unpaused.notify_all()
        try:
            while True:
                if self._queue.get_nowait() is None:
                    self._queue.put_nowait(None)
                    break
        except queue.Empty:
            pass
        try:
            while True:
                entry = self._ready.get_nowait()
                if entry is None:
                    self._ready.put_nowait(None)
                    break
                entry[0].cleanup()
        except queue.Empty:
            pass

    def pause(self) -> None:
        """Pause current in-process audio and defer queued speech."""
        with self._lock:
            self._is_paused = True
            playing = self._playing
            if playing is None:
                return
            if playing.is_pausable:
                playing.pause()
            else:
                playing.stop()

    def resume(self) -> None:
        """Carry on after `pause`."""
        with self._lock:
            self._is_paused = False
            self._unpaused.notify_all()
            if self._playing is not None:
                self._playing.resume()

    def interrupt(self) -> None:
        """Drop queued speech and stop current playback."""
        with self._lock:
            self._generation += 1
            self._is_paused = False
            self._unpaused.notify_all()
            playing = self._playing
        self.clear()
        if playing is not None:
            playing.stop()

    def speak(self, text: str, is_stale: "IsStale" = None) -> None:
        """Speak *text* now, falling back locally when needed."""
        generation = self._generation
        utterance = self._prepare(text, is_stale)
        if utterance is not None:
            self._play_prepared((utterance, is_stale, generation, True))

    def warm_up(self) -> None:
        """Load a local in-process backend's model on a background thread once."""
        self._pool.warm_up()

    def restart_backends(self) -> None:
        """Drop the cached backends so the next sentence builds fresh ones."""
        self._pool.restart()

    def close(self) -> None:
        """Stop playback and release the lock file."""
        self._cut_off()
        worker = self._speech_thread()
        self._stop(join_timeout=0)
        self._release_backends(worker)
        wait_for_streams_to_close(_STREAM_CLOSE_WAIT_SECONDS)

    def drain(self) -> None:
        """Drain queued speech for the configured timeout, then stop."""
        with self._lock:
            self._is_closed = True
            self._unpaused.notify_all()
        # Taken before the join, which Ctrl-C can interrupt.
        worker = self._speech_thread()
        try:
            self._stop(self._config.drain_timeout)
        finally:
            self._cut_off()
            self._release_backends(worker)

    def _is_speaker_closed(self) -> bool:
        with self._lock:
            return self._is_closed

    def _enqueue(
        self,
        item: "str | Callable[[], str]",
        is_stale: "IsStale" = None,
        voice: str = "",
        cut_when_stale: bool = True,
    ) -> None:
        if not self.is_enabled:
            return
        if self._worker is None:
            self._import_audio_before_exit_handler()
        with self._lock:
            if self._is_closed:
                return
            if self._worker is None:
                self._worker = threading.Thread(
                    target=self._prepare_queue,
                    name=f"{CFG.ROOT_GROUP_NAME}-speech",
                    daemon=True,
                )
                self._player = threading.Thread(
                    target=self._play_ready,
                    name=f"{CFG.ROOT_GROUP_NAME}-speech-player",
                    daemon=True,
                )
                self._worker.start()
                self._player.start()
                atexit.register(self._drain_at_exit)
            self._queue.put((item, is_stale, self._generation, voice, cut_when_stale))

    def _import_audio_before_exit_handler(self) -> None:
        """Import sounddevice before `_drain_at_exit` so PortAudio tears down last."""
        if self._player_mode != "command" and is_in_process_available():
            guard_exit_handler()

    def _prepare(self, text: str, is_stale: "IsStale") -> Utterance | None:
        if not text.strip() or (is_stale is not None and is_stale()):
            return None
        return self._create_with_fallback(text)

    def _play_prepared(
        self, entry: "_ReadySpeech", waits: "Callable[[], bool] | None" = None
    ) -> None:
        utterance, is_stale, generation, cut_when_stale = entry
        with self._lock:
            while (
                self._is_paused
                and not self._is_closed
                and generation == self._generation
            ):
                self._unpaused.wait()
            if (
                self._is_cut_off
                or (self._is_paused and self._is_closed)
                or not self.is_enabled
                or generation != self._generation
                or (is_stale is not None and is_stale())
            ):
                utterance.cleanup()
                return
            self._playing = utterance
        played = threading.Event()
        if is_stale is not None and cut_when_stale:
            threading.Thread(
                target=_stop_when_stale,
                args=(utterance, is_stale, played),
                daemon=True,
            ).start()
        try:
            play(utterance, self._config, waits)
        finally:
            played.set()
            with self._lock:
                self._playing = None
            utterance.cleanup()

    def _create_with_fallback(self, text: str) -> Utterance:
        backends = self._pool.get_backends()
        failures: list[str] = []
        for index, backend in enumerate(backends):
            later = backends[index + 1 :]
            if backend.needs_zrb_playback and not self._should_speak_in_process(later):
                continue
            try:
                return self._create_utterance(backend, text, later)
            except Exception as exc:
                logger.warning(f"Speech backend {backend.name} failed: {exc}")
                failures.append(f"{backend.name}: {exc}")
        reason = "; ".join(failures) or "none can play here"
        raise RuntimeError(f"No speech backend could speak ({reason})")

    def _create_utterance(
        self,
        backend: AnySpeechBackend,
        text: str,
        later: "list[AnySpeechBackend]",
    ) -> Utterance:
        is_remote = is_page_voice_selected()
        if self._should_speak_in_process(later):
            audio, reason = self._pool.render_audio(backend, text)
            if audio is None:
                self._pool.record_render_failure(backend)
                if is_remote:
                    raise RuntimeError(
                        f"Speech backend {backend.name} made no audio to post to "
                        "the face server, and nothing on this machine may say it"
                    )
                logger.warning(
                    f"Speech backend {backend.name} could not render audio to play "
                    f"in process ({reason}); "
                    f"{self._describe_fallback_player(backend, later)}: "
                    f"{spoken_excerpt(text)}"
                )
            else:
                self._pool.record_render_success(backend)
                self._played_in_process = True
                return PcmUtterance(
                    audio,
                    block_frames=self._config.player_block_frames,
                    read_ahead=self._config.player_read_ahead,
                    prebuffer_seconds=self._config.player_prebuffer_seconds,
                    fallback=self._program_fallback(backend, later, text),
                    on_device_error=None if is_remote else self._handle_device_error,
                    device_is_resting=self._is_device_resting,
                    volume=self._volume,
                )
        self._played_in_process = False
        return backend.create_utterance(text)

    def _stand_ins(self, later: "list[AnySpeechBackend]") -> "list[AnySpeechBackend]":
        return [other for other in later if not other.needs_zrb_playback]

    def _describe_fallback_player(
        self, backend: AnySpeechBackend, later: "list[AnySpeechBackend]"
    ) -> str:
        if not backend.needs_zrb_playback or self._stand_ins(later):
            return "a player program plays it instead"
        return "this sentence goes unsaid"

    def _program_fallback(
        self,
        backend: AnySpeechBackend,
        later: "list[AnySpeechBackend]",
        text: str,
    ) -> Callable[[], Utterance] | None:
        if is_page_voice_selected():
            return None
        if not backend.needs_zrb_playback:
            return lambda: self._program_speaks(backend, text)
        stand_ins = self._stand_ins(later)
        if not stand_ins:
            return None
        spoken_by = stand_ins[0]
        return lambda: self._program_speaks(spoken_by, text)

    def _program_speaks(self, backend: AnySpeechBackend, text: str) -> Utterance:
        self._played_in_process = False
        return backend.create_utterance(text)

    def _can_play_in_process(self) -> bool:
        if is_page_voice_selected():
            return True
        return (
            self._player_mode != "command"
            and is_in_process_available()
            and not is_device_wedged()
        )

    def _should_speak_in_process(self, later: "list[AnySpeechBackend]") -> bool:
        if not self._can_play_in_process():
            return False
        if not self._is_device_resting():
            return True
        return not self._stand_ins(later)

    def _is_device_resting(self) -> bool:
        with self._lock:
            failed_at = self._device_failed_at
        if failed_at is None:
            return False
        return time.monotonic() < failed_at + _DEVICE_RETRY_SECONDS

    def _handle_device_error(self, exc: Exception) -> None:
        with self._lock:
            is_first = not self._has_said_device_failed
            self._has_said_device_failed = True
            self._device_failed_at = time.monotonic()
        if not is_first:
            return
        if is_device_wedged():
            logger.warning(
                f"Could not use the audio device to play speech in process "
                f"({exc}); the device is written off for this session, and a "
                "player program says the sentences after it"
            )
            return
        logger.warning(
            f"Could not use the audio device to play speech in process "
            f"({exc}); it is left alone for {_DEVICE_RETRY_SECONDS:g}s, and "
            "the devices are read again before it is tried"
        )

    def _prepare_queue(self) -> None:
        while (entry := self._queue.get()) is not None:
            item, is_stale, generation, voice, cut_when_stale = entry
            token = current_speech_voice.set(voice)
            try:
                text = item() if callable(item) else item
                utterance = self._prepare(text, is_stale)
            except Exception as exc:
                logger.warning(f"Speech failed: {exc}")
                continue
            finally:
                current_speech_voice.reset(token)
            if utterance is None:
                continue
            if self._is_cut_off:
                utterance.cleanup()
                continue
            self._ready.put((utterance, is_stale, generation, cut_when_stale))
        self._ready.put(None)
        self._player_finished.wait()
        self._pool.close()

    def _play_ready(self) -> None:
        try:
            while (entry := self._ready.get()) is not None:
                _utterance, is_stale, generation, _cut_when_stale = entry
                try:
                    self._play_prepared(
                        entry, lambda: self._is_still_wanted(is_stale, generation)
                    )
                except Exception as exc:
                    logger.warning(f"Speech failed: {exc}")
        finally:
            self._player_finished.set()

    def _is_still_wanted(self, is_stale: "IsStale", generation: int) -> bool:
        with self._lock:
            if self._is_cut_off or not self.is_enabled:
                return False
            if generation != self._generation:
                return False
        return is_stale is None or not is_stale()

    def _drain_at_exit(self) -> None:
        try:
            self.drain()
        except KeyboardInterrupt:
            pass
        finally:
            wait_for_streams_to_close(_STREAM_CLOSE_WAIT_SECONDS)

    def _cut_off(self) -> None:
        with self._lock:
            self._is_closed = self._is_cut_off = True
            self._unpaused.notify_all()
            playing = self._playing
        self.clear()
        if playing is not None:
            playing.stop()

    def _speech_thread(self) -> "threading.Thread | None":
        """The thread that makes sentences, which lets the backends go when it
        ends, or None when speech never started one."""
        with self._lock:
            return self._worker

    def _stop(self, join_timeout: float | None) -> None:
        if self._lock_file_held:
            self._lock_file_held = False
            unregister_lock_file(self._lock_file)
        with self._lock:
            worker, self._worker = self._worker, None
            player, self._player = self._player, None
        if worker is not None:
            atexit.unregister(self._drain_at_exit)
            self._queue.put(None)
            deadline = None if join_timeout is None else time.monotonic() + join_timeout
            worker.join(join_timeout)
            if player is not None:
                remaining = None if deadline is None else deadline - time.monotonic()
                player.join(None if remaining is None else max(remaining, 0))

    def _release_backends(self, worker: "threading.Thread | None") -> None:
        """Wait, for a bounded time, until the backends zrb built are let go.

        The speech thread lets them go once its last sentence is made and
        played, so a speaker that never started one lets them go here. A caller
        that returned without waiting let the process exit while a Pipecat
        pipeline was still being cancelled on that daemon thread, and the
        pipeline's tasks were destroyed pending."""
        if worker is None:
            self._pool.close()
            return
        worker.join(BACKEND_RELEASE_WAIT_SECONDS)
        if worker.is_alive():
            logger.warning(
                "The speech thread is still busy with its last sentence; "
                "its backends are let go when it ends"
            )


def _resolve_player(player: str | None) -> str:
    mode = (player or "auto").strip().lower()
    if mode in _PLAYERS:
        return mode
    logger.warning(f"Unknown speech player {player!r}: use auto or command; auto it is")
    return "auto"


def _stop_when_stale(
    utterance: Utterance, is_stale: "Callable[[], bool]", played: threading.Event
) -> None:
    while not played.wait(_STALE_POLL_SECONDS):
        if is_stale():
            utterance.stop()
            return
