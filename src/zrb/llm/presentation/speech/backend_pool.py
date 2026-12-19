"""Speech backend caching, warm-up, failure tracking, and fallback resolution."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import replace
from typing import TYPE_CHECKING

from zrb.config.config import CFG
from zrb.llm.presentation.speech.backend.any_speech_backend import AnySpeechBackend
from zrb.llm.presentation.speech.config import SpeechConfig

if TYPE_CHECKING:
    from zrb.llm.presentation.speech.backend.audio import SpeechAudio

_RENDER_FAILURES_BEFORE_RESTART = 3
_RENDER_ATTEMPTS = 2
_SPOKEN_EXCERPT_CHARS = 60


class SpeechBackendPool:
    """Own cached speech backends, warm-up state, and consecutive render failures."""

    def __init__(
        self,
        config: SpeechConfig,
        *,
        create_backend: Callable[
            [str | AnySpeechBackend, SpeechConfig], AnySpeechBackend
        ],
        can_play_in_process: Callable[[], bool],
        is_closed: Callable[[], bool],
        logger: logging.Logger,
    ) -> None:
        self._config = config
        self._create_backend = create_backend
        self._can_play_in_process = can_play_in_process
        self._is_closed = is_closed
        self._logger = logger
        self._lock = threading.Lock()
        self._building = threading.Lock()
        self._backends: list[AnySpeechBackend] | None = None
        self._owned_backends: list[AnySpeechBackend] = []
        self._failing_backend: AnySpeechBackend | None = None
        self._failed_renders = 0
        self._is_warming_up = False
        self._is_warmed_up = False
        self._warm_up_generation = 0
        self._is_restart_pending = False

    def get_backends(self) -> list[AnySpeechBackend]:
        """Return this pool's cached backends, building or restarting if needed."""
        with self._building:
            return self._get_backends_unlocked()

    def warm_up(self) -> None:
        """Load a local in-process backend's model on a daemon thread once per set."""
        with self._lock:
            if self._is_warmed_up or self._is_warming_up or self._is_closed():
                return
            self._is_warming_up = True
            generation = self._warm_up_generation
            backends = self._backends
        threading.Thread(
            target=self._run_warm_up,
            args=(generation, backends),
            name=f"{CFG.ROOT_GROUP_NAME}-speech-warm-up",
            daemon=True,
        ).start()

    def restart(self) -> None:
        """Drop cached backends so the next sentence builds fresh ones."""
        with self._lock:
            self._is_restart_pending = False
            if self._is_closed():
                return
            self._backends = None
            owned, self._owned_backends = self._owned_backends, []
            self._failing_backend = None
            failed_renders, self._failed_renders = self._failed_renders, 0
            self._warm_up_generation += 1
            self._is_warmed_up = False
        if failed_renders:
            self._logger.warning(
                f"Replacing the speech backend after {failed_renders} sentence(s) "
                "it could not render"
            )
        for backend in owned:
            backend.close()

    def close(self) -> None:
        """Close all zrb-owned backends; caller-supplied backends are left open."""
        with self._lock:
            self._backends = []
            owned, self._owned_backends = self._owned_backends, []
        for backend in owned:
            backend.close()

    def record_render_failure(self, backend: AnySpeechBackend) -> None:
        """Count *backend*'s consecutive failures and mark for restart past threshold."""
        with self._lock:
            if backend is not self._failing_backend:
                self._failing_backend = backend
                self._failed_renders = 0
            self._failed_renders += 1
            if self._failed_renders < _RENDER_FAILURES_BEFORE_RESTART:
                return
            self._is_restart_pending = True

    def record_render_success(self, backend: AnySpeechBackend) -> None:
        """Clear *backend*'s failure streak after a successful render."""
        with self._lock:
            if backend is self._failing_backend:
                self._failing_backend = None
                self._failed_renders = 0

    def render_audio(
        self, backend: AnySpeechBackend, text: str
    ) -> "tuple[SpeechAudio | None, Exception | None]":
        """Render *text* with *backend*, retrying local voices once on empty audio."""
        attempts = _RENDER_ATTEMPTS if backend.is_local else 1
        reason: Exception | None = None
        for _ in range(attempts):
            try:
                audio = backend.create_audio(text)
            except Exception as exc:
                reason = exc
            else:
                if audio is not None:
                    return audio, None
                reason = RuntimeError("it made no audio")
        return None, reason

    def should_use_local_fallback(self, backend: AnySpeechBackend) -> bool:
        """Whether a local engine may serve as a fallback behind *backend*."""
        if not self._can_play_in_process():
            return True
        return not (backend.is_local and backend.needs_zrb_playback)

    def _get_backends_unlocked(self) -> list[AnySpeechBackend]:
        with self._lock:
            is_restart_pending = self._is_restart_pending
        if is_restart_pending:
            self.restart()
        if self._backends is None:
            backends = self._build_backends()
            with self._lock:
                self._backends = backends
                self._owned_backends = [
                    backend
                    for backend in backends
                    if backend is not self._config.backend
                ]
        return self._backends

    def _build_backends(self) -> list[AnySpeechBackend]:
        config = self._config
        requested = self._create_backend(config.backend or "auto", config)
        backends = [requested]
        if self.should_use_local_fallback(requested):
            local = self._create_backend("auto", replace(config, voice=""))
            if local.name != requested.name:
                backends.append(local)
        return backends

    def _run_warm_up(
        self, generation: int, backends: "list[AnySpeechBackend] | None"
    ) -> None:
        try:
            self._warm_one_word(generation, backends)
        finally:
            with self._lock:
                self._is_warming_up = False
                if generation == self._warm_up_generation:
                    self._is_warmed_up = True

    def _is_generation_stale(self, generation: int) -> bool:
        with self._lock:
            return generation != self._warm_up_generation

    def _warm_one_word(
        self, generation: int, backends: "list[AnySpeechBackend] | None"
    ) -> None:
        try:
            if self._is_generation_stale(generation):
                return
            if backends is None:
                backends = self.get_backends()
                if self._is_generation_stale(generation):
                    return
            backend = backends[0]
            if not (
                backend.is_local
                and backend.needs_zrb_playback
                and self._can_play_in_process()
            ):
                return
            audio = backend.create_audio("Hi.")
            if audio is not None:
                audio.close()
        except (ImportError, OSError, RuntimeError, ValueError) as exc:
            self._logger.debug(f"Speech warm-up failed: {exc}")


def spoken_excerpt(text: str) -> str:
    """Return a short repr excerpt of *text* for failure logging."""
    if len(text) <= _SPOKEN_EXCERPT_CHARS:
        return repr(text)
    return repr(text[:_SPOKEN_EXCERPT_CHARS] + "...")
