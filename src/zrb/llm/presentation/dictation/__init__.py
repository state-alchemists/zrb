"""Speech-to-text for chat sessions: `enable_dictation` adds on-demand and
hands-free voice input."""

from zrb.llm.presentation.dictation.backend import (
    AnyDictationBackend,
    AnyTranscriptionStream,
    GoogleDictationBackend,
    MultimodalDictationBackend,
    OpenAIDictationBackend,
    VoskDictationBackend,
)
from zrb.llm.presentation.dictation.config import DictationConfig
from zrb.llm.presentation.dictation.feature import (
    DICTATION_OFF,
    HANDS_FREE,
    ON_DEMAND,
    enable_dictation,
    get_dictation_mode,
)
from zrb.llm.presentation.dictation.listen import MicState, listen, record

__all__ = [
    "DICTATION_OFF",
    "HANDS_FREE",
    "ON_DEMAND",
    "AnyDictationBackend",
    "AnyTranscriptionStream",
    "DictationConfig",
    "GoogleDictationBackend",
    "MicState",
    "MultimodalDictationBackend",
    "OpenAIDictationBackend",
    "VoskDictationBackend",
    "enable_dictation",
    "get_dictation_mode",
    "listen",
    "record",
]
