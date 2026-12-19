"""Building the dictation backend a config names.

``vosk``, ``openai``, ``google``, ``multimodal`` and ``sensevoice`` are built here
from the resolved `DictationConfig`; any other name is looked for in
`stt_registry` and run as a Pipecat service. A backend of your own is returned
untouched.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from zrb.llm.presentation.dictation.backend.any_dictation_backend import (
    AnyDictationBackend,
)
from zrb.llm.presentation.dictation.backend.google import GoogleDictationBackend
from zrb.llm.presentation.dictation.backend.multimodal import MultimodalDictationBackend
from zrb.llm.presentation.dictation.backend.openai import OpenAIDictationBackend
from zrb.llm.presentation.dictation.backend.pipecat.backend import (
    PipecatDictationBackend,
)
from zrb.llm.presentation.dictation.backend.sensevoice import SenseVoiceDictationBackend
from zrb.llm.presentation.dictation.backend.vosk import VoskDictationBackend
from zrb.llm.presentation.voice.registry import stt_registry

if TYPE_CHECKING:
    from zrb.llm.presentation.dictation.config import DictationConfig


def get_dictation_backend(
    backend: "str | AnyDictationBackend", config: "DictationConfig"
) -> AnyDictationBackend:
    """*backend* itself, or the one it names, built from the resolved *config*:
    ``vosk``, ``openai``, ``google``, ``multimodal``, ``sensevoice``, or a speech-to-text
    service registered with ``stt_manager`` (``whisper``, ``moonshine``,
    ``funasr``, or one a project registered)."""
    if isinstance(backend, AnyDictationBackend):
        return backend
    name = backend.strip().lower() or "vosk"
    builtin = _get_builtin_backend(name, config)
    if builtin is not None:
        return builtin
    # A Pipecat speech-to-text service, built-in or registered in code. It
    # transcribes through a pipeline of its own, so nothing else about the
    # session changes and the name is resolved by the service's own manager.
    if stt_registry.get(name) is not None:
        return PipecatDictationBackend(name, config)
    raise ValueError(
        f"unknown dictation backend {backend!r}: use vosk, openai, google, "
        f"multimodal, sensevoice, {', '.join(stt_registry.names())}, or an "
        "AnyDictationBackend"
    )


def _get_builtin_backend(
    name: str, config: "DictationConfig"
) -> AnyDictationBackend | None:
    """Build the built-in backend named by *name*, or return ``None`` for a
    name that may identify a registered speech service."""
    factory = _BUILTIN_BACKEND_FACTORIES.get(name)
    if factory is None:
        return None
    return factory(config)


def _create_vosk(config: "DictationConfig") -> VoskDictationBackend:
    return VoskDictationBackend(
        config.vosk_model_name or "",
        config.vosk_model_url or "",
        config.vosk_download_timeout,
        config.vosk_max_download_mb,
        config.vosk_max_uncompressed_mb,
        config.vosk_max_file_mb,
        config.vosk_max_files,
        confidence=config.vosk_confidence,
    )


def _create_openai(config: "DictationConfig") -> OpenAIDictationBackend:
    return OpenAIDictationBackend(
        config.openai_model or "",
        base_url=config.openai_base_url or None,
        language=config.language or None,
    )


def _create_google(config: "DictationConfig") -> GoogleDictationBackend:
    return GoogleDictationBackend(
        config.google_model or "", instruction=config.transcribe_prompt or None
    )


def _create_multimodal(config: "DictationConfig") -> MultimodalDictationBackend:
    return MultimodalDictationBackend(instruction=config.transcribe_prompt or None)


def _create_sensevoice(config: "DictationConfig") -> SenseVoiceDictationBackend:
    return SenseVoiceDictationBackend(
        config.sensevoice_model,
        language=config.language or "",
        num_threads=config.sensevoice_threads,
    )


_BUILTIN_BACKEND_FACTORIES = {
    "vosk": _create_vosk,
    "openai": _create_openai,
    "google": _create_google,
    "multimodal": _create_multimodal,
    "sensevoice": _create_sensevoice,
}
