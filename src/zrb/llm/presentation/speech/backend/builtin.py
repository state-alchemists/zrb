"""Building the speech backend a config names.

``auto`` picks the local engine this machine has; ``termux``, ``say``,
``espeak-ng``, ``openai`` and ``gemini`` are built here from the resolved
`SpeechConfig`, and any other name is looked for in `tts_registry` and run as a
Pipecat service.
"""

from __future__ import annotations

import shutil
from collections.abc import Callable
from typing import TYPE_CHECKING

from zrb.llm.presentation.speech.backend.any_speech_backend import AnySpeechBackend
from zrb.llm.presentation.speech.backend.gemini import GeminiSpeechBackend
from zrb.llm.presentation.speech.backend.local_command import LocalCommandBackend
from zrb.llm.presentation.speech.backend.openai import OpenAISpeechBackend
from zrb.llm.presentation.speech.backend.pipecat.backend import PipecatSpeechBackend
from zrb.llm.presentation.speech.backend.termux import TermuxSpeechBackend
from zrb.llm.presentation.voice.registry import tts_registry
from zrb.util.platform import is_termux

if TYPE_CHECKING:
    from zrb.llm.presentation.speech.config import SpeechConfig


def get_speech_backend(
    backend: "str | AnySpeechBackend", config: "SpeechConfig"
) -> AnySpeechBackend:
    """Return *backend* or construct the named backend from *config*."""
    if isinstance(backend, AnySpeechBackend):
        return backend
    name = backend.strip().lower() or "auto"
    if name == "auto":
        name = _get_local_backend_name()
    create = _BUILTIN_BACKENDS.get(name)
    if create is not None:
        return create(config)
    # Pipecat services render audio for zrb's in-process playback.
    if tts_registry.get(name) is not None:
        return PipecatSpeechBackend(name, config)
    raise ValueError(
        f"unknown speech backend {backend!r}: use auto, termux, say, espeak-ng, "
        f"openai, gemini, {', '.join(tts_registry.names())}, or an AnySpeechBackend"
    )


def _get_local_backend_name() -> str:
    if is_termux() and shutil.which("termux-tts-speak"):
        return "termux"
    return "say" if shutil.which("say") else "espeak-ng"


def _create_termux(config: "SpeechConfig") -> AnySpeechBackend:
    return TermuxSpeechBackend(
        language=config.termux_language or None,
        voice_name=config.voice or None,
        engine=config.termux_engine or None,
        region=config.termux_region or None,
        rate=config.termux_rate,
        pitch=config.termux_pitch,
        stream=config.termux_stream or None,
    )


def _create_say(config: "SpeechConfig") -> AnySpeechBackend:
    return LocalCommandBackend(
        "say",
        "-r",
        config.voice or "",
        config.rate or 0,
        render_timeout=config.render_timeout,
    )


def _create_espeak(config: "SpeechConfig") -> AnySpeechBackend:
    voice = config.voice or "en-us+m3"
    return LocalCommandBackend(
        "espeak-ng", "-s", voice, config.rate or 0, render_timeout=config.render_timeout
    )


def _create_openai(config: "SpeechConfig") -> AnySpeechBackend:
    return OpenAISpeechBackend(
        voice=config.voice or "alloy",
        model=config.openai_model or "",
        base_url=config.openai_base_url or "",
        timeout=config.timeout or None,
        wav_player=config.wav_player or "",
        style=config.style or "",
        stall_timeout=config.stall_timeout,
    )


def _create_gemini(config: "SpeechConfig") -> AnySpeechBackend:
    return GeminiSpeechBackend(
        voice=config.voice or "Sulafat",
        model=config.gemini_model or "",
        timeout=config.timeout or None,
        wav_player=config.wav_player or "",
        style=config.style or "",
        prompt=config.gemini_prompt,
        style_prompt=config.gemini_style_prompt,
    )


_BUILTIN_BACKENDS: dict[str, Callable[["SpeechConfig"], AnySpeechBackend]] = {
    "termux": _create_termux,
    "say": _create_say,
    "espeak-ng": _create_espeak,
    "openai": _create_openai,
    "gemini": _create_gemini,
}
