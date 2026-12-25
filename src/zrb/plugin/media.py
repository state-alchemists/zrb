"""Speech, camera and microphone names for a plugin that gives zrb a face or a voice.

Backends and configs resolve on first access (PEP 562), so importing this module
loads no `zrb.llm` module. The three `get_*` readers answer what a page needs to
know about the voice features without the plugin importing their internals; each
returns an empty value rather than raising when the feature is off.
See `docs/llm/plugin-api.md`.
"""

from typing import TYPE_CHECKING

from zrb.plugin.lazy_exports import resolve_export

if TYPE_CHECKING:
    from zrb.llm.presentation.camera import CameraConfig
    from zrb.llm.presentation.camera.backend.builtin import get_camera_backend
    from zrb.llm.presentation.camera.feature import capture_photo
    from zrb.llm.presentation.speech import SpeechConfig, enable_speech
    from zrb.llm.presentation.speech.backend.any_speech_backend import AnySpeechBackend
    from zrb.llm.presentation.speech.backend.audio import SpeechAudio
    from zrb.llm.presentation.speech.backend.builtin import get_speech_backend
    from zrb.llm.presentation.speech.player import is_speaking

__all__ = [
    "SpeechConfig",
    "enable_speech",
    "AnySpeechBackend",
    "SpeechAudio",
    "get_speech_backend",
    "is_speaking",
    "CameraConfig",
    "get_camera_backend",
    "capture_photo",
    "get_listen_mode",
    "get_talk_command",
    "get_remote_voice_url",
]

_LAZY_EXPORTS = {
    "SpeechConfig": "zrb.llm.presentation.speech",
    "enable_speech": "zrb.llm.presentation.speech",
    "AnySpeechBackend": "zrb.llm.presentation.speech.backend.any_speech_backend",
    "SpeechAudio": "zrb.llm.presentation.speech.backend.audio",
    "get_speech_backend": "zrb.llm.presentation.speech.backend.builtin",
    "is_speaking": "zrb.llm.presentation.speech.player",
    "CameraConfig": "zrb.llm.presentation.camera",
    "get_camera_backend": "zrb.llm.presentation.camera.backend.builtin",
    "capture_photo": "zrb.llm.presentation.camera.feature",
}

_DEPRECATED: dict[str, str] = {}


def get_listen_mode() -> str:
    """How zrb listens to the microphone: `hands_free`, `on_demand` or `off`.

    The page uses it to listen on its own (hands-free) or to offer a tap to talk
    (on demand). It is read for the session that asks, so call it inside a run.
    """
    # lazy: transitively heavy — the dictation package loads its backends and the
    # voice stack; a plugin that never asks should not pay for it.
    from zrb.llm.presentation.dictation import get_dictation_mode

    return str(get_dictation_mode())


def get_talk_command() -> str:
    """The command that starts and stops an on-demand recording, `/voice` by default.

    Empty when `LLM_DICTATION_COMMANDS` names none.
    """
    # lazy: transitively heavy — config pulls importlib.metadata, and a plugin
    # that only reads the version check should not pay for it.
    from zrb.config.config import CFG

    commands = CFG.LLM_DICTATION_COMMANDS
    return str(commands[0]) if commands else ""


def get_remote_voice_url() -> str | None:
    """The face server's base URL when the voice lives there, else `None`.

    `None` means the microphone and speaker stay on this machine.
    """
    # lazy: transitively heavy — the face server contract reads CFG and the
    # network helpers; only a plugin that serves the page needs them.
    from zrb.llm.contracts.util.face_server import get_remote_url

    return get_remote_url()


def __getattr__(name: str) -> object:
    """Resolve a speech or camera export on first access (PEP 562)."""
    return resolve_export(__name__, _LAZY_EXPORTS, name, _DEPRECATED)


def __dir__() -> list[str]:
    """Keep lazily-exported names visible to `dir()` (PEP 562)."""
    return sorted(set(globals()) | set(_LAZY_EXPORTS))
