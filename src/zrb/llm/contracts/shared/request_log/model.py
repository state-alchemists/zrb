"""Request-log data model, reason constants, and token-count extraction."""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from datetime import datetime
from typing import cast

from zrb.llm.contracts.shared.usage_log import as_cost, as_datetime, as_int
from zrb.util.string.name import get_conversation_key

# Record field -> `RequestUsage` attribute, where the two names differ.
COUNT_ATTR = {
    "input_tokens": "input_tokens",
    "output_tokens": "output_tokens",
    "cache_read_tokens": "cache_read_tokens",
    "cache_write_tokens": "cache_write_tokens",
    "reasoning_tokens": "output_reasoning_tokens",
}

REASON_OPENING = "opening"
REASON_FOLLOW_UP = "follow_up"
REASON_RETRY = "retry"
REASON_RESUME = "resume"
REASON_CONTINUE = "continue"
REASON_HOOK = "hook"
REASON_MEMORY_WEEK = "memory_week"
REASON_SHELL_JUDGE = "shell_judge"
REASON_NAMER = "namer"
REASON_SUMMARIZER = "summarizer"
REASON_SIDE_QUESTION = "side_question"
REASON_DICTATION_JUDGE = "dictation_judge"
REASON_SPEECH_REPAIR = "speech_repair"
REASON_PLEASE = "please"
REASON_CHANGELOG = "changelog"


@dataclass(frozen=True)
class RequestRecord:
    """One model request, as it is written to the request log."""

    timestamp: datetime
    model: str
    session: str
    component: str
    reason: str
    turn: str
    index: int
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    reasoning_tokens: int
    prompt_messages: int
    prompt_hash: str
    hook: str = ""
    cost: float | None = None
    # What this request changed in the beginning its conversation's previous
    # request sent (`prefix_change`): `None` when none was seen in this process.
    prefix_change: dict[str, object] | None = None

    @property
    def session_key(self) -> str:
        """The conversation this request belongs to, stable across a rename."""
        return get_conversation_key(self.session)

    def to_dict(self) -> dict[str, object]:
        """Serialize the row, keeping its timestamp readable."""
        raw = dataclasses.asdict(self)
        raw["timestamp"] = self.timestamp.isoformat()
        return raw

    @classmethod
    def from_dict(cls, raw: dict[str, object]) -> "RequestRecord":
        """Rebuild a row; raises when *raw* is not one."""
        return cls(
            timestamp=as_datetime(raw["timestamp"]),
            model=str(raw["model"]),
            session=str(raw["session"]),
            component=str(raw["component"]),
            reason=str(raw["reason"]),
            turn=str(raw["turn"]),
            index=as_int(raw, "index"),
            prompt_messages=as_int(raw, "prompt_messages"),
            prompt_hash=str(raw["prompt_hash"]),
            hook=str(raw.get("hook") or ""),
            cost=as_cost(raw.get("cost")),
            prefix_change=_as_change(raw.get("prefix_change")),
            **{name: as_int(raw, name) for name in COUNT_ATTR},
        )


def counts_of_request(usage: object) -> dict[str, int]:
    """The five token fields of one request's usage, as plain integers."""
    return {
        name: _as_count(getattr(usage, attr, 0)) for name, attr in COUNT_ATTR.items()
    }


def _as_change(value: object) -> dict[str, object] | None:
    return cast("dict[str, object]", value) if isinstance(value, dict) else None


def _as_count(value: object) -> int:
    return int(cast(int, value)) if isinstance(value, (int, float)) else 0
