"""The status badges a dictation session shows."""

from __future__ import annotations

from zrb.llm.presentation.dictation.config import DictationConfig
from zrb.llm.presentation.dictation.cutter import MicState

# Badge emoji are wide by default; variation-selector emoji may be counted as two
# columns by prompt_toolkit while terminals draw them one, causing overlap.
TRANSCRIBING = "📝 transcribing…"
MAX_PARTIAL_CHARS = 40
MIC_STATE_BADGES = {
    MicState.HEARING: "👂 hearing you…",
    MicState.PAUSED: "🔇 mic paused while speaking",
}
_LISTENING = "🎤 listening"


def get_listening_badge(config: DictationConfig) -> str:
    """The resting badge, naming the backend when it is not the local default."""
    service = _get_named_service(config)
    if not service:
        return _LISTENING
    return f"{_LISTENING} · {service}"


def _get_named_service(config: DictationConfig) -> str:
    backend = config.backend
    if not isinstance(backend, str):
        return ""
    name = backend.strip().lower()
    return "" if name in ("", "vosk") else name
