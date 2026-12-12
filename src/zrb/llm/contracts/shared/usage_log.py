"""A local, append-only record of what each LLM run cost.

`RunUsage` carries every number a cost review needs — input, output, cache read
and write, request and tool-call counts, and a `cost` when the model is priced.
This module writes one JSON line per completed run, so `/usage` can answer what
a session, a day or a week consumed without asking a provider anything.

The record holds numbers only: no prompt text, no tool arguments, no file
content. Names are the non-numeric fields — a tool's, which says what ran
without saying what it was given, and the hook's, which says which of the
AGENT-type hooks spent the tokens. That is what lets the log be written by
default instead of behind an opt-in.
"""

from __future__ import annotations

import dataclasses
import json
import os
import time
from collections.abc import Callable, Collection, Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import TYPE_CHECKING, TypeVar, cast

from zrb.config.config import CFG
from zrb.llm.contracts.shared.agent_state import get_current_ui
from zrb.llm.contracts.shared.feature_config import get_session_ui
from zrb.llm.contracts.util.spoken_reply import OUTPUT_TOOL_NAME
from zrb.util.string.name import get_conversation_key

if TYPE_CHECKING:
    from zrb.llm.engine.agent.types import RunUsage

# The record a month file holds. Nothing here reads a record's fields: the
# window and the conversation are the caller's `select`, which is what lets one
# reader serve the summed log (`usage_log`) and the per-request one
# (`request_log`) without either owning the other's shape.
_Record = TypeVar("_Record")
_MONTH_FORMAT = "%Y-%m"
_FILE_PREFIX = "usage-"
_FILE_SUFFIX = ".jsonl"
_INT_FIELDS = (
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
    "reasoning_tokens",
    "requests",
    "tool_calls",
    "unmeasured_requests",
)
# A tool return that did not succeed: it raised, or asked the model to retry.
_FAILED_OUTCOMES = ("failed", "retried")
# What closes a tool call: its own return, or the older retry prompt a provider
# wrote before pydantic-ai folded retries into `ToolReturnPart(outcome="retried")`.
_ANSWERING_KINDS = ("tool-return", "retry-prompt")
# Record field -> `RunUsage` attribute, where the two names differ.
_USAGE_ATTR = {"reasoning_tokens": "output_reasoning_tokens"}
# What kind of work a line accounts for. A record of an unknown kind still counts
# as a turn: a reader that drops what it does not recognise would lose tokens the
# user paid for, which is worse than filing them one section too wide.
KIND_TURN = "turn"
"""One agent round: what a conversation's turn consumed."""
KIND_SUMMARIZATION = "summarization"
"""One compaction: what replacing a history with a summary consumed."""

# Which model call a line belongs to. `kind` says *when* the work happened and
# this says *who* spent the tokens; a compaction is both, a hook's review is
# neither. The vocabulary is deliberately short: a component earns a name when a
# reader would act differently on seeing it in `/usage`, not because it is a
# distinct module. `COMPONENT_OTHER` is the honest name for a call site nobody
# has tagged yet — never drop such a line, which would lose tokens the user paid
# for.
COMPONENT_MAIN = "main_agent"
"""The conversation's own rounds."""
COMPONENT_SUMMARIZER = "summarizer"
"""One compaction, whole."""
COMPONENT_HOOK = "hook_agent"
"""An AGENT-type hook: the memory reviewer, the finish-nudge judge, the week note."""
COMPONENT_AUTO_NAMER = "auto_namer"
"""The topic slug a conversation gets after its first message."""
COMPONENT_SHELL_JUDGE = "shell_judge"
"""The approval judge (ADR-0141)."""
COMPONENT_SUBAGENT = "subagent"
"""A delegated sub-agent's own rounds."""
COMPONENT_SPEECH_REPAIR = "speech_repair"
"""The line written for a reply that marked no `<spoken>` block."""
COMPONENT_ANALYZE_FILE = "analyze_file"
"""`AnalyzeFile`: the extractor one file's answer is written from."""
COMPONENT_ANALYZE_CODE = "analyze_code"
"""`AnalyzeCode`: the extractor and summarizer a repository pass is made of."""
COMPONENT_WEB_FETCH = "web_fetch"
"""`WebFetch`: the summarizer that reads a fetched page down to its content."""
COMPONENT_ATTACHMENT = "attachment"
"""The multimodal model describing a binary the main model cannot read."""
COMPONENT_DICTATION = "dictation"
"""The multimodal backend turning a recording into text."""
COMPONENT_OTHER = "other"
"""A call site that is not tagged yet."""

# A line with no component names it by kind: only the summarizer wrote a
# compaction line, and the turn runner wrote every other one.
_LEGACY_COMPONENT = {
    KIND_SUMMARIZATION: COMPONENT_SUMMARIZER,
}

# Set while a nested run is not the conversation's own: the sub-agent that owns
# the run tags it, and every line written underneath inherits it without the
# call sites knowing who called them.
_current_component: ContextVar[str] = ContextVar(
    "usage_component", default=COMPONENT_MAIN
)


@contextmanager
def usage_component(component: str) -> Iterator[None]:
    """Attribute every line written inside this block to *component*."""
    token = _current_component.set(component)
    try:
        yield
    finally:
        _current_component.reset(token)


def current_component() -> str:
    """The component a line written right now belongs to."""
    return _current_component.get()


def current_conversation_name() -> str:
    """The conversation a line written right now belongs to, or "".

    The session's own UI is the authority, because it is the one the user sees
    and it is bound for the whole conversation (`_bound_session_ui`), so a
    compaction, a judge, a hook and a namer all read the same name. A run's UI
    is the fallback for a headless task that was handed one.

    A name here is not the identity: `UsageRecord.session_key` strips the slug a
    rename appends, so a name read before a rename still files the line in the
    same conversation.
    """
    for ui in (get_session_ui(), get_current_ui()):
        session = getattr(ui, "session", None)
        name = getattr(session, "conversation_session_name", "")
        if name:
            return str(name)
    return ""


# Why a compaction ran, as its record spells it. `LIMIT_TOKEN` and
# `LIMIT_MESSAGE` can appear together: a history can cross both checks at once.
COMPACTION_FORCED = "forced"
"""A person asked for it (`/compress`); no limit was reached."""
LIMIT_TOKEN = "token"
LIMIT_MESSAGE = "message"
LIMIT_BOTH = "token and message"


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
    and priced separately (ADR-0058), and folding them into a per-turn estimate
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
    # The AGENT-type hook that spent them, by the name it is registered under,
    # when `component` is `hook_agent`. Empty on every other line, and on every
    # line written before this field existed — which is why a component's hook
    # rows add up to less than the component until the field has been written
    # for a whole window.
    hook: str = ""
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
        (`bold-arch-1234` -> `bold-arch-1234-greetings`, ADR-0109), so the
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


def usage_store_path(when: datetime, directory: str | None = None) -> str:
    """The month file a record at *when* belongs to.

    One file per month, so a week's question reads one file and a month's reads
    one — rather than one growing file that every query has to scan whole.
    """
    return store_path(_FILE_PREFIX, when, directory)


def store_path(prefix: str, when: datetime, directory: str | None = None) -> str:
    """The month file of the log named by *prefix* that *when* belongs to."""
    base = directory if directory is not None else CFG.LLM_USAGE_DIR
    return os.path.join(base, f"{prefix}{when.strftime(_MONTH_FORMAT)}{_FILE_SUFFIX}")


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


def record_usage(
    usage: RunUsage,
    *,
    model: str,
    session: str = "",
    kind: str = KIND_TURN,
    duration_ms: int = 0,
    when: datetime | None = None,
    tool_counts: dict[str, int] | None = None,
    tool_errors: dict[str, int] | None = None,
    component: str | None = None,
    hook: str = "",
    context: ContextComposition | None = None,
    turn: str = "",
    budget: RoundBudget | None = None,
) -> UsageRecord | None:
    """Append one run to the log.

    *component* names what spent the tokens; left out, it is whatever
    `usage_component` set around the call, and `main_agent` outside one.
    *hook* names the AGENT-type hook that ran, when *component* is
    `hook_agent`: the name it is registered under, which is the only thing that
    tells the reviewer's spend from the judge's.
    *session* left empty is the ambient conversation's — see `record_totals`.
    *context* is where this request's input went, written only for the round
    that opened a turn.
    *turn* names the turn the line belongs to, so the per-request rows written
    underneath it (`request_log`) can be read against this sum.
    *budget* is what the compaction trigger would have seen at this round's
    boundary. Nothing acts on it.
    *tool_counts* is the per-tool breakdown read off the run's messages; when it
    is given, it also decides the run's `tool_calls`, because it is the same
    question asked once. The provider's own count only counts calls that ran to
    completion — a failed, retried or deferred call is not in it, and the output
    call that carries the answer is not either — so the two numbers beside each
    other in one record would disagree, and `/usage` published both.

    Returns the record that was written, or ``None`` when the log could not be
    written — a full disk or a read-only home must not fail the turn that
    produced the numbers.
    """
    totals = UsageTotals()
    totals.add(usage, model=model)
    if tool_counts is not None:
        totals.tool_calls = sum(tool_counts.values())
    return record_totals(
        totals,
        session=session,
        kind=kind,
        duration_ms=duration_ms,
        when=when,
        tool_counts=tool_counts,
        tool_errors=tool_errors,
        component=component,
        hook=hook,
        context=context,
        turn=turn,
        budget=budget,
    )


def record_totals(
    totals: UsageTotals,
    *,
    session: str = "",
    kind: str = KIND_TURN,
    duration_ms: int = 0,
    when: datetime | None = None,
    tool_counts: dict[str, int] | None = None,
    tool_errors: dict[str, int] | None = None,
    compaction: CompactionDetail | None = None,
    component: str | None = None,
    hook: str = "",
    context: ContextComposition | None = None,
    turn: str = "",
    budget: RoundBudget | None = None,
) -> UsageRecord | None:
    """Append one line for *totals*, under the same contract as `record_usage`."""
    if _is_empty(totals):
        return None
    if not session:
        # An auxiliary call — the judge, a hook, the namer, a side question —
        # runs inside a conversation and is never handed its name. Without
        # this its tokens land in `today` and never in `/usage session`, which
        # is the window the new section is read in. `session_key` strips the
        # slug a rename appends, so an older name still names the same
        # conversation.
        session = current_conversation_name()
    record = UsageRecord(
        timestamp=when if when is not None else datetime.now(timezone.utc),
        model=totals.model,
        session=session,
        kind=kind,
        duration_ms=duration_ms,
        cost=totals.cost,
        component=component if component is not None else current_component(),
        hook=hook,
        turn=turn,
        tool_counts=dict(tool_counts or {}),
        tool_errors=dict(tool_errors or {}),
        compaction=compaction,
        context=context,
        budget=budget,
        **{name: getattr(totals, name) for name in _INT_FIELDS},
    )
    return _write_record(record)


def record_agent_usage(
    result: object,
    *,
    component: str,
    hook: str = "",
    model: str = "",
    session: str = "",
    duration_ms: int = 0,
    when: datetime | None = None,
) -> UsageRecord | None:
    """Write one line for a finished `agent.run(...)`, under *component*.

    *hook* is the name of the AGENT-type hook the run belonged to, when
    *component* is `hook_agent`: a hook's own registered name, handed down from
    the config that built it, so `/usage` can say which hook spent the tokens
    instead of pooling six of them under one row.

    Every auxiliary model call zrb makes has a `RunResult` in hand when it
    finishes and no line in the log: the only writer is the turn runner, which
    never sees it. This is the writer for them: it takes the result, so a call
    site does not have to reach into it for its usage and its model, and it
    writes through `record_usage`, so an empty run still writes nothing.

    *session* left empty is the conversation the call ran inside: an auxiliary
    call is never handed a name, and a judge's tokens should count toward the
    session whose command it judged.

    The per-tool breakdown is read off the result's own messages, as the turn
    runner reads it off the round's: without it the line carried the provider's
    `tool_calls` beside an empty `tool_counts`, and `/usage` published two
    numbers for one question. The output call that carries the answer is left
    out of both, exactly as `count_tool_calls` leaves it out for a round.
    """
    # `RunResult` and `StreamedRunResult` both expose `usage` as a property
    # returning `RunUsage`. Reading it is the whole job: a `RunUsage` is also
    # callable, through a V1 shim that returns itself and a deprecation
    # warning, so `usage()` would cost a warning and buy nothing.
    usage = cast("RunUsage | None", getattr(result, "usage", None))
    if usage is None:
        return None
    if not model:
        # The agent answers with the model it actually used, which is more than
        # a call site knows: the request may have been routed or defaulted.
        model = str(getattr(getattr(result, "response", None), "model_name", "") or "")
    new_messages = getattr(result, "new_messages", None)
    messages = new_messages() if callable(new_messages) else None
    # None, not {}, when the messages could not be read: no per-tool detail
    # means "unknown", and the provider's own count is what is left.
    measured = isinstance(messages, list)
    calls, errors = count_tool_calls(
        messages if measured else [],
        output_tool_name=OUTPUT_TOOL_NAME,
        pending_call_ids=pending_tool_call_ids(getattr(result, "output", None)),
    )
    return record_usage(
        usage,
        model=model,
        session=session,
        duration_ms=duration_ms,
        component=component,
        hook=hook,
        when=when,
        tool_counts=calls if measured else None,
        tool_errors=errors if measured else None,
    )


def _write_record(record: UsageRecord) -> UsageRecord | None:
    """Append *record* to its month file, or ``None`` when the file system refused it."""
    path = usage_store_path(record.timestamp)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record.to_dict(), ensure_ascii=False) + "\n")
    except OSError:
        CFG.LOGGER.debug(f"Usage log not written: {path}", exc_info=True)
        return None
    return record


def read_records(
    *,
    since: datetime | None = None,
    until: datetime | None = None,
    session_key: str | None = None,
    directory: str | None = None,
) -> list[UsageRecord]:
    """Every record in the window, oldest first.

    *session_key* selects one conversation by its stable key rather than its
    display name, so a conversation renamed after its first turn still
    answers for that turn (`UsageRecord.session_key`).

    A line that cannot be parsed is skipped rather than raised: one corrupt byte
    from a killed process must not make the whole history unreadable.
    """
    records: list[UsageRecord] = []
    for path in store_files(_FILE_PREFIX, since, until, directory):
        records.extend(
            read_month_file(
                path,
                _parse_line,
                lambda record: is_within_window(record.timestamp, since, until)
                and (session_key is None or record.session_key == session_key),
            )
        )
    records.sort(key=lambda record: record.timestamp)
    return records


def store_files(
    prefix: str,
    since: datetime | None,
    until: datetime | None,
    directory: str | None,
) -> list[str]:
    """The month files of the log named by *prefix* that can hold a line in the window.

    A bound is read as an instant, then named in UTC: files are named by the
    UTC month of the record, so local midnight on the 1st in a zone ahead of
    UTC can still belong to the previous UTC month's file (UTC+14 asks for
    January while the record sits in December).

    With no lower bound every file in the directory is a candidate and the
    upper bound is applied per record — walking forward from year 1 instead
    would build tens of thousands of month paths that cannot exist.
    """
    base = directory if directory is not None else CFG.LLM_USAGE_DIR
    if since is None:
        return _files_in(base, prefix)
    start = as_datetime(since).astimezone(timezone.utc)
    end = (
        as_datetime(until).astimezone(timezone.utc)
        if until is not None
        else datetime.now(timezone.utc)
    )
    candidates = [
        store_path(prefix, month, base) for month in _months_between(start, end)
    ]
    return [path for path in candidates if os.path.exists(path)]


def _months_between(start: datetime, end: datetime) -> list[datetime]:
    """The first day of each month from *start* to *end*, inclusive."""
    months: list[datetime] = []
    year, month = start.year, start.month
    while (year, month) <= (end.year, end.month):
        months.append(datetime(year, month, 1, tzinfo=timezone.utc))
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return months


def _files_in(base: str, prefix: str) -> list[str]:
    """Every file of the log named by *prefix* in *base*, in name order (which is month order)."""
    try:
        names = os.listdir(base)
    except OSError:
        return []
    return [
        os.path.join(base, name)
        for name in sorted(names)
        if name.startswith(prefix) and name.endswith(_FILE_SUFFIX)
    ]


def is_within_window(
    at: datetime, since: datetime | None, until: datetime | None
) -> bool:
    """Whether *at* falls inside the window; a missing bound is unbounded.

    Both logs bound a read the same way, and both compare an aware record
    against a bound a caller may have left naive — `as_datetime` normalises
    that rather than letting the comparison raise.
    """
    if since is not None and at < as_datetime(since):
        return False
    return until is None or at <= as_datetime(until)


def read_month_file(
    path: str,
    parse: Callable[[str], _Record | None],
    select: Callable[[_Record], bool],
) -> list[_Record]:
    """The records of one month file that *parse* accepts and *select* keeps.

    An unreadable file is empty and an unreadable line is skipped: a damaged log
    costs the records it cannot parse, never the whole read.
    """
    try:
        with open(path, encoding="utf-8") as handle:
            lines = handle.readlines()
    except OSError:
        return []
    records: list[_Record] = []
    for line in lines:
        record = parse(line)
        if record is None or not select(record):
            continue
        records.append(record)
    return records


def parse_line(
    line: str, from_dict: Callable[[dict[str, object]], _Record], what: str
) -> _Record | None:
    """One JSONL line as a record via *from_dict*, or ``None`` when it is not
    one. *what* names the line in the debug log."""
    text = line.strip()
    if not text:
        return None
    try:
        return from_dict(json.loads(text))
    except (json.JSONDecodeError, KeyError, TypeError, ValueError):
        CFG.LOGGER.debug(f"Skipping an unreadable {what}: {text[:80]}")
        return None


def _parse_line(line: str) -> UsageRecord | None:
    return parse_line(line, UsageRecord.from_dict, "usage line")


def count_tool_calls(
    messages: Iterable[object],
    output_tool_name: str = "",
    pending_call_ids: Collection[str] = (),
) -> tuple[dict[str, int], dict[str, int]]:
    """Calls and failures per tool name across a run's *messages*.

    Read off the messages the run already holds, once per round, so nothing
    runs per token or per tool call. A call is a tool-call part; a failure is a
    tool return whose outcome is `failed` or `retried` (the tool raised, the model
    sent bad arguments, or the tool asked to be retried), the older retry
    prompt addressed to a tool, or a call that never got a return at all — a
    name that does not exist, or a round that stopped before the answer came
    back. Parts are read by their `part_kind` rather than their class, which
    keeps this module free of a `pydantic_ai` import. Only names are kept —
    never arguments.

    *output_tool_name* is the agent's output tool: its call carries the answer
    rather than doing work, so it is left out of both maps. That makes the count
    a count of the tools the model reached for, which is what a reader asks.

    *pending_call_ids* are the calls the run left waiting on purpose — deferred
    for a tool this build does not host, or held for approval — so a call with
    no result yet is not a failure. A caller that cannot say passes none, and
    then every unanswered call counts as one.
    """
    calls: dict[str, int] = {}
    errors: dict[str, int] = {}
    answered: set[str] = set()
    unanswered: list[tuple[str, str]] = []
    for part in _tool_parts(messages):
        kind, name, call_id = _named_part(part)
        if not name or name == output_tool_name:
            continue
        if kind == "tool-call":
            calls[name] = calls.get(name, 0) + 1
            unanswered.append((call_id, name))
        elif _is_failure(part, kind):
            errors[name] = errors.get(name, 0) + 1
        if kind in _ANSWERING_KINDS and call_id:
            # An older retry prompt answers the call it rejects just as a
            # retried return does; without this its call is counted twice.
            answered.add(call_id)
    _count_the_unanswered(unanswered, answered, pending_call_ids, errors)
    return calls, errors


def _tool_parts(messages: Iterable[object]) -> Iterator[object]:
    """Every part of every message, or nothing when a message holds none."""
    for message in messages:
        yield from getattr(message, "parts", None) or ()


def _named_part(part: object) -> tuple[str, str, str]:
    """(kind, tool name, call id) of a part that names a tool, else empty strings.

    A part with no name is not a tool part: a prose part, a reasoning part, or a
    return the framework wrote for the whole response.
    """
    kind = getattr(part, "part_kind", "")
    name = getattr(part, "tool_name", None)
    if not isinstance(name, str) or not name:
        return "", "", ""
    call_id = getattr(part, "tool_call_id", "")
    return kind, name, call_id if isinstance(call_id, str) else ""


def _is_failure(part: object, kind: str) -> bool:
    """Whether a part is a failure notice rather than a result."""
    if kind == "retry-prompt":
        return True
    return kind == "tool-return" and getattr(part, "outcome", "") in _FAILED_OUTCOMES


def _count_the_unanswered(
    unanswered: list[tuple[str, str]],
    answered: set[str],
    pending_call_ids: Collection[str],
    errors: dict[str, int],
) -> None:
    """Add one failure for every call that never got a result.

    A call with no id cannot be matched to a result in a history written before
    ids were kept; it is left out rather than guessed at.
    """
    for call_id, name in unanswered:
        if not call_id or call_id in answered or call_id in pending_call_ids:
            continue
        errors[name] = errors.get(name, 0) + 1


def pending_tool_call_ids(output: object) -> set[str]:
    """The ids of the calls a run left waiting, not failed.

    A deferred `output` is a run that stopped on purpose: the model asked for
    tools this process hands to someone else, or for calls a person has yet to
    approve. Those calls carry no tool return, and `count_tool_calls` would
    read that silence as a failure, so a writer that can see the output hands
    the ids over. Anything else — a plain answer, a sentence, a test double —
    leaves nothing waiting.
    """
    # lazy: heavy third-party — a deferred output is rare, and this module's
    # counter is otherwise free of pydantic_ai.
    from pydantic_ai import DeferredToolRequests

    if not isinstance(output, DeferredToolRequests):
        return set()
    waiting: list[object] = []
    for field_name in ("calls", "approvals"):
        parts = getattr(output, field_name, ())
        # A test double standing in for the output carries neither as a list;
        # nothing is waiting there, and nothing may be read out of a mock.
        if isinstance(parts, (list, tuple)):
            waiting.extend(parts)
    waiting_ids: set[str] = set()
    for part in waiting:
        call_id = getattr(part, "tool_call_id", "")
        if isinstance(call_id, str) and call_id:
            waiting_ids.add(call_id)
    return waiting_ids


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


def as_int(raw: dict[str, object], key: str) -> int:
    """The integer at *key* in a persisted row; a non-number is a ``ValueError``."""
    value = raw[key]
    if not isinstance(value, (int, float)):
        raise ValueError(f"{key} is not a number: {value!r}")
    return int(value)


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
    """What the trigger saw at a round boundary, or ``None`` where the line does not say.

    Optional detail, like the composition: a malformed one is dropped rather than
    making the record — and the tokens it cost — unreadable. Every line written
    before this field existed answers ``None``, which is also the answer for an
    auxiliary call that has no round boundary to describe.

    `budget`'s two booleans and its gap are read leniently: a hand-edited or
    half-written line that carries the counts but not the flags still describes
    the send it measured.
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
    """Where a request's input went, or ``None`` where the line does not say.

    Optional detail, like the compaction reason: a malformed one is dropped
    rather than making the record — and the tokens it cost — unreadable. Every
    line written before this field existed answers ``None``.
    """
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
    """Why a compaction ran, or ``None`` where the line does not say.

    Optional detail, like the tool counts: a malformed one is dropped rather
    than making the record — and the tokens it cost — unreadable. Every line
    written before this field existed answers ``None``.
    """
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
