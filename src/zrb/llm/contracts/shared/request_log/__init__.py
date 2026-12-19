"""One log row per model request, so a turn's spend can be read where it was made."""

from zrb.llm.contracts.shared.request_log.fingerprint import (
    fingerprint_message,
    prompt_digest,
)
from zrb.llm.contracts.shared.request_log.model import (
    REASON_CHANGELOG,
    REASON_CONTINUE,
    REASON_DICTATION_JUDGE,
    REASON_FOLLOW_UP,
    REASON_HOOK,
    REASON_MEMORY_WEEK,
    REASON_NAMER,
    REASON_OPENING,
    REASON_PLEASE,
    REASON_RESUME,
    REASON_RETRY,
    REASON_SHELL_JUDGE,
    REASON_SIDE_QUESTION,
    REASON_SPEECH_REPAIR,
    REASON_SUMMARIZER,
    RequestRecord,
    counts_of_request,
)
from zrb.llm.contracts.shared.request_log.store import (
    read_requests,
    record_requests,
    record_round_requests,
    record_standalone_requests,
    requests_store_path,
)

__all__ = [
    "REASON_CHANGELOG",
    "REASON_CONTINUE",
    "REASON_DICTATION_JUDGE",
    "REASON_FOLLOW_UP",
    "REASON_HOOK",
    "REASON_MEMORY_WEEK",
    "REASON_NAMER",
    "REASON_OPENING",
    "REASON_PLEASE",
    "REASON_RESUME",
    "REASON_RETRY",
    "REASON_SHELL_JUDGE",
    "REASON_SIDE_QUESTION",
    "REASON_SPEECH_REPAIR",
    "REASON_SUMMARIZER",
    "RequestRecord",
    "counts_of_request",
    "fingerprint_message",
    "prompt_digest",
    "read_requests",
    "record_requests",
    "record_round_requests",
    "record_standalone_requests",
    "requests_store_path",
]
