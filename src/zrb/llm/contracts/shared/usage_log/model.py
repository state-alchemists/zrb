"""The persisted usage shape, its totals, and the conversions a row is read with."""

from __future__ import annotations

import dataclasses
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from zrb.config.config import CFG
from zrb.llm.contracts.shared.usage_log.constants import (
    _INT_FIELDS,
    _LEGACY_COMPONENT,
    _USAGE_ATTR,
    COMPACTION_FORCED,
    COMPACTION_IDLE,
    COMPONENT_MAIN,
)
from zrb.util.string.name import get_conversation_key

if TYPE_CHECKING:
    from zrb.llm.contracts.types import RunUsage


def record_to_dict(record: "UsageRecord") -> dict[str, object]:
    """Serialize a log record, keeping its timestamp readable."""
    raw = dataclasses.asdict(record)
    raw["timestamp"] = record.timestamp.isoformat()
    return raw


@dataclass(frozen=True)
class CompactionDetail:
    """What a compaction saw when it fired, and why it fired at all.

    Carried on the compaction's own record, because `/usage` can already say
    what a compaction cost and nothing says why it ran: the trigger is the
    configured threshold *less the system prompt*, the window can fire on
    message count alone, and `/compress` fires on neither. A reader with the
    cost and not the reason is looking at half a decision.

    `allowed_tokens` is the effective allowance the history was measured
    against: the configured trigger less `prompt_tokens`, floored at one, so a
    system prompt that outgrows the trigger leaves a one-token allowance rather
    than a negative one — in that case the pair does not add back up to the
    configured trigger. A forced compaction answers no limit, so its three token
    fields are zero and the renderer prints them as unknown rather than as
    nothing.
    """

    reason: str
    history_tokens: int
    allowed_tokens: int
    prompt_tokens: int
    messages: int
    window: int

    @classmethod
    def forced(cls, messages: int, window: int | None = None) -> "CompactionDetail":
        """A compaction a person asked for, which answers no limit.

        The token fields stay zero: nothing was measured, and the renderer says
        `forced` rather than printing zeroes as a history that measured nothing.
        *window* defaults to the configured one — the window such a history would
        have been measured against had the trigger decided.
        """
        return cls(
            reason=COMPACTION_FORCED,
            history_tokens=0,
            allowed_tokens=0,
            prompt_tokens=0,
            messages=messages,
            window=CFG.LLM_HISTORY_SUMMARIZATION_WINDOW if window is None else window,
        )

    @classmethod
    def idle(
        cls, history_tokens: int, gate_tokens: int, messages: int
    ) -> "CompactionDetail":
        """A compaction a quiet chat ran before the trigger was reached.

        *gate_tokens* is the share of the trigger the history had to reach
        (`LLM_IDLE_COMPACTION_THRESHOLD_RATIO`), and it rides in
        `allowed_tokens`: it is the line this history was measured against. No
        system prompt is measured outside a turn, so `prompt_tokens` stays zero.
        """
        return cls(
            reason=COMPACTION_IDLE,
            history_tokens=history_tokens,
            allowed_tokens=gate_tokens,
            prompt_tokens=0,
            messages=messages,
            window=CFG.LLM_HISTORY_SUMMARIZATION_WINDOW,
        )


@dataclass(frozen=True)
class ContextComposition:
    """What the request a turn opened with was made of, by zrb's own counter.

    An estimate, not a bill: `input_tokens` on the same record is what the
    provider reported for that request, and the two differ by whatever framing
    the provider adds. Kept beside those totals rather than in them, because the
    question this answers — *where* the input went — is one a single number
    cannot.

    Recorded on the first round of a turn, since that is the request it
    describes: later rounds carry the messages this one's answer produced, so a
    composition copied onto them would describe a history that no longer exists.

    Tool definitions are not counted here. They are constant per configuration
    and priced separately (ADR-0055), and folding them into a per-turn estimate
    would make a fixed cost look like a moving one.
    """

    prompt_tokens: int
    history_tokens: int
    message_tokens: int

    @property
    def total_tokens(self) -> int:
        """What this counter says the request cost, before the provider's framing."""
        return self.prompt_tokens + self.history_tokens + self.message_tokens


@dataclass(frozen=True)
class RoundBudget:
    """What the compaction trigger would have seen at a round boundary.

    Written on every round and acted on by nothing: it records what the trigger
    would have seen at this boundary. Nothing on a line with this field changed
    what was sent.

    `history_tokens` is zrb's own count of the history, the number the trigger
    compares against its threshold less the system prompt — not the record's
    `input_tokens`, which adds the system prompt and the typed message.
    `requests_before` is how many calls the turn had already made at this
    boundary: a mid-turn rule is gated on that count, because a compaction costs
    a fixed charge and only a long streak of calls above the threshold repays it.

    `tool_tokens` is what the tool results older than the probe's window carry,
    and `mask_resend_tokens` what masking them would have to be paid for: a
    provider's prompt cache is a prefix, so every message after the oldest masked
    one is sent again at full price. `is_over_trigger` answers the trigger's own
    question — either limit, tokens or the message window — and `is_result_pending`
    records the one reason a mid-turn compaction would have been refused: a round
    that is about to resume approved calls must not have its history rewritten.
    """

    requests_before: int
    history_tokens: int
    messages: int
    tool_tokens: int
    mask_resend_tokens: int
    trigger_tokens: int
    system_tokens: int
    message_window: int
    is_over_trigger: bool
    is_result_pending: bool
    gap_seconds: float | None

    @property
    def allowed_tokens(self) -> int:
        """The history allowance the trigger measures against, floored at one."""
        return max(1, self.trigger_tokens - self.system_tokens)


@dataclass(frozen=True)
class UsageRecord:
    """One completed run, as it is written to the log.

    A field added after a line was written reads back as its default, so an
    empty value means "not recorded", not "nothing happened".
    """

    timestamp: datetime
    model: str
    session: str
    kind: str
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    reasoning_tokens: int
    requests: int
    tool_calls: int
    unmeasured_requests: int
    duration_ms: int
    cost: float | None
    # Which model call spent these tokens. A line without one reads back by kind.
    component: str = COMPONENT_MAIN
    # Registered hook name when `component` is `hook_agent`, else empty.
    hook: str = ""
    # Registered sub-agent name when `component` is `subagent`, else empty.
    agent: str = ""
    # The turn this line belongs to: the same id on every round of one turn and
    # on the per-request rows underneath it (`request_log`).
    turn: str = ""
    # Calls and failures per tool name. A line without them reads back as empty.
    tool_counts: dict[str, int] = field(default_factory=dict)
    tool_errors: dict[str, int] = field(default_factory=dict)
    # Why a compaction ran. Absent on a turn.
    compaction: CompactionDetail | None = None
    # Where the input went, on the round that opened a turn. Absent on later
    # rounds and on auxiliary calls.
    context: ContextComposition | None = None
    # What the trigger would have seen at this round's boundary. A dry run: no
    # line carrying it sent anything different. Absent on auxiliary calls.
    budget: RoundBudget | None = None

    def __post_init__(self) -> None:
        """Count the cached part back in when a provider left it out of *input*.

        `input_tokens` is the whole prompt here — the cache columns are a part of
        it, not a subtraction from it (`cache_hit_ratio`). One adapter reports the
        uncached remainder instead, so its lines read `input 4, cache write
        68,704`, and every share taken from them goes negative. A prompt is at
        least as large as the part of it that was cached, so a line below that is
        read as the exclusive shape and repaired here: on the way in from a
        provider, and on the way back out of a file written before this ran.
        """
        cached = self.cache_read_tokens + self.cache_write_tokens
        if self.input_tokens < cached:
            object.__setattr__(self, "input_tokens", self.input_tokens + cached)

    @property
    def cache_hit_ratio(self) -> float:
        """Fraction of input tokens served from the provider's prompt cache.

        The definition pydantic-ai uses (`RunUsage.cache_hit_ratio`):
        `cache_read_tokens / input_tokens`. It is a ratio rather than a
        subtraction because `input_tokens` already includes the cached reads for
        every provider, which is what makes the number comparable across them.
        """
        if not self.input_tokens:
            return 0.0
        return self.cache_read_tokens / self.input_tokens

    @property
    def session_key(self) -> str:
        """The conversation this run belongs to, stable across a rename.

        A conversation is renamed after its first message
        (`bold-arch-1234` -> `bold-arch-1234-greetings`, ADR-0045), so the
        display name in `session` cannot identify it: the first turn's row
        would be filed under a name the session no longer answers to.
        `get_conversation_key` strips the topic slug a rename appends, which
        is the same identity sub-agent transcripts and session ownership
        already key on. A run with no session name has an empty key.
        """
        return get_conversation_key(self.session)

    def to_dict(self) -> dict[str, object]:
        return record_to_dict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, object]) -> UsageRecord:
        """Rebuild a record; raises when *raw* is not one."""
        kind = str(raw["kind"])
        return cls(
            timestamp=as_datetime(raw["timestamp"]),
            model=str(raw["model"]),
            session=str(raw["session"]),
            kind=kind,
            duration_ms=as_int(raw, "duration_ms"),
            cost=as_cost(raw.get("cost")),
            component=str(
                raw.get("component") or _LEGACY_COMPONENT.get(kind, COMPONENT_MAIN)
            ),
            hook=str(raw.get("hook") or ""),
            agent=str(raw.get("agent") or ""),
            turn=str(raw.get("turn") or ""),
            tool_counts=_as_name_counts(raw.get("tool_counts")),
            tool_errors=_as_name_counts(raw.get("tool_errors")),
            compaction=_as_compaction(raw.get("compaction")),
            context=_as_context(raw.get("context")),
            budget=_as_budget(raw.get("budget")),
            input_tokens=as_int(raw, "input_tokens"),
            output_tokens=as_int(raw, "output_tokens"),
            cache_read_tokens=as_int(raw, "cache_read_tokens"),
            cache_write_tokens=as_int(raw, "cache_write_tokens"),
            reasoning_tokens=as_int(raw, "reasoning_tokens"),
            requests=as_int(raw, "requests"),
            tool_calls=as_int(raw, "tool_calls"),
            unmeasured_requests=as_int(raw, "unmeasured_requests"),
        )


class UsageTotals:
    """Counts added up over several model calls, and the cost that came with them.

    A compaction is one charge made of a handful of calls — one per chunk, the
    consolidation when there are several, a shortening attempt when the snapshot
    runs long — and `/usage` reports the event, so the calls are added here
    before a line is written. `cost` stays ``None`` until a call reports one: an
    unpriced total is unknown, never free.

    Mutable on purpose. The calls happen at the leaves of the summarizer's call
    tree, and handing a return value back up through every level would change
    six signatures to carry one number.
    """

    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    reasoning_tokens: int = 0
    requests: int = 0
    tool_calls: int = 0
    unmeasured_requests: int = 0
    cost: float | None = None
    model: str = ""

    def add(self, usage: RunUsage, model: str = "") -> None:
        """Fold one call's numbers in."""
        for name in _INT_FIELDS:
            setattr(
                self,
                name,
                getattr(self, name) + _count_of(usage, _USAGE_ATTR.get(name, name)),
            )
        cost = _cost_of(usage)
        if cost is not None:
            self.cost = cost if self.cost is None else self.cost + cost
        if model:
            self.model = model


def get_elapsed_ms(started_at: float) -> int:
    """Milliseconds since a `time.monotonic()` reading, for `duration_ms`.

    The writer cannot measure what it did not run, so a call site that runs an
    agent itself times it and hands the number over. Monotonic rather than wall
    clock: a clock correction mid-run must not make a duration negative.
    """
    return int((time.monotonic() - started_at) * 1000)


def as_int(raw: dict[str, object], key: str) -> int:
    """The integer at *key* in a persisted row; a non-number is a ``ValueError``."""
    value = raw[key]
    if not isinstance(value, (int, float)):
        raise ValueError(f"{key} is not a number: {value!r}")
    return int(value)


def as_cost(value: object) -> float | None:
    """A persisted cost, or ``None`` when the row carries none.

    A non-number is a ``ValueError``: a written line that says something the
    reader cannot price is a malformed row, not an unpriced one.
    """
    if value is None:
        return None
    if not isinstance(value, (int, float)):
        raise ValueError(f"cost is not a number: {value!r}")
    return float(value)


def as_datetime(value: object) -> datetime:
    """A timezone-aware datetime; a naive one is read as UTC.

    Records are always written aware, so the normalisation is for the window
    bounds a caller passes in — comparing an aware record to a naive bound
    raises, and `/usage` must not fail because a caller left the zone off.
    """
    if isinstance(value, datetime):
        parsed = value
    else:
        parsed = datetime.fromisoformat(str(value))
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed


def _is_empty(usage: "RunUsage | UsageTotals") -> bool:
    """True when the run reported nothing at all — no request, no tokens.

    A provider that answers without usage data still reports the request; a
    value object carrying neither is not a run worth a line. That also keeps a
    mocked agent in a test from writing a zero row for every round.
    """
    if _count_of(usage, "requests") or _count_of(usage, "unmeasured_requests"):
        return False
    return not any(
        _count_of(usage, name)
        for name in ("input_tokens", "output_tokens", "cache_read_tokens")
    )


def _count_of(usage: "RunUsage | UsageTotals", name: str) -> int:
    """One integer field of *usage*, or 0 where the provider reported none."""
    value = getattr(usage, name, 0)
    return int(value) if isinstance(value, (int, float)) else 0


def _cost_of(usage: RunUsage) -> float | None:
    """The run's cost when pydantic-ai priced it, else ``None``.

    ``None`` is not zero: a local model has no price and an unpriced model has
    an unknown one, and `/usage` must say so rather than print a free run.
    """
    value = getattr(usage, "cost", None)
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _as_name_counts(value: object) -> dict[str, int]:
    """A `{name: count}` map; anything else, and any bad entry, is dropped.

    These fields are optional detail, so a malformed one must not make the
    whole line — and its token counts — unreadable."""
    if not isinstance(value, dict):
        return {}
    return {
        name: int(count)
        for name, count in value.items()
        if isinstance(name, str)
        and isinstance(count, (int, float))
        and not isinstance(count, bool)
    }


def _as_budget(value: object) -> RoundBudget | None:
    """What the trigger saw at a round boundary, or ``None`` when absent or malformed.

    `budget`'s booleans and gap are read leniently so partial records remain readable.
    """
    if not isinstance(value, dict):
        return None
    try:
        return RoundBudget(
            requests_before=int(value["requests_before"]),
            history_tokens=int(value["history_tokens"]),
            messages=int(value["messages"]),
            tool_tokens=int(value["tool_tokens"]),
            mask_resend_tokens=int(value["mask_resend_tokens"]),
            trigger_tokens=int(value["trigger_tokens"]),
            system_tokens=int(value["system_tokens"]),
            message_window=int(value["message_window"]),
            is_over_trigger=bool(value.get("is_over_trigger")),
            is_result_pending=bool(value.get("is_result_pending")),
            gap_seconds=_as_gap(value.get("gap_seconds")),
        )
    except (KeyError, TypeError, ValueError):
        return None


def _as_gap(value: object) -> float | None:
    """A wait in seconds, or ``None`` when the line does not carry one."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _as_context(value: object) -> ContextComposition | None:
    """Where a request's input went, or ``None`` when absent or malformed."""
    if not isinstance(value, dict):
        return None
    try:
        return ContextComposition(
            prompt_tokens=int(value["prompt_tokens"]),
            history_tokens=int(value["history_tokens"]),
            message_tokens=int(value["message_tokens"]),
        )
    except (KeyError, TypeError, ValueError):
        return None


def _as_compaction(value: object) -> CompactionDetail | None:
    """Why a compaction ran, or ``None`` when absent or malformed."""
    if not isinstance(value, dict):
        return None
    try:
        return CompactionDetail(
            reason=str(value["reason"]),
            history_tokens=int(value["history_tokens"]),
            allowed_tokens=int(value["allowed_tokens"]),
            prompt_tokens=int(value["prompt_tokens"]),
            messages=int(value["messages"]),
            window=int(value["window"]),
        )
    except (KeyError, TypeError, ValueError):
        return None
