"""Writing, reading and filtering the persisted usage rows."""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from datetime import datetime, timezone
from typing import TYPE_CHECKING, TypeVar, cast

from zrb.config.config import CFG
from zrb.llm.contracts.shared.usage_log.constants import (
    _FILE_PREFIX,
    _FILE_SUFFIX,
    _INT_FIELDS,
    _MONTH_FORMAT,
    COMPONENT_HOOK,
    COMPONENT_SUBAGENT,
    KIND_TURN,
)
from zrb.llm.contracts.shared.usage_log.context import (
    current_caller,
    current_component,
    current_conversation_name,
)
from zrb.llm.contracts.shared.usage_log.model import (
    CompactionDetail,
    ContextComposition,
    RoundBudget,
    UsageRecord,
    UsageTotals,
    _is_empty,
    as_datetime,
)
from zrb.llm.contracts.shared.usage_log.tool_tally import (
    count_tool_calls,
    pending_tool_call_ids,
)
from zrb.llm.contracts.util.spoken_reply import OUTPUT_TOOL_NAME

if TYPE_CHECKING:
    from zrb.llm.contracts.types import RunUsage

_Record = TypeVar("_Record")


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
    caller = current_caller()
    resolved_component = component if component is not None else current_component()
    record = UsageRecord(
        timestamp=when if when is not None else datetime.now(timezone.utc),
        model=totals.model,
        session=session,
        kind=kind,
        duration_ms=duration_ms,
        cost=totals.cost,
        component=resolved_component,
        # A writer that names the hook or the sub-agent passes it; every round
        # underneath it inherits the name from the ambient caller instead, which
        # is what puts a hook's later tool rounds under the hook that fired them.
        hook=hook or (caller if resolved_component == COMPONENT_HOOK else ""),
        agent=caller if resolved_component == COMPONENT_SUBAGENT else "",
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
    costs the records it cannot parse, never the whole read, and a read that
    fails part-way returns the records before the failure.
    """
    records: list[_Record] = []
    try:
        with open(path, encoding="utf-8") as handle:
            for line in handle:
                record = parse(line)
                if record is None or not select(record):
                    continue
                records.append(record)
    except OSError:
        # A file that fails mid-read keeps what was read before it did.
        return records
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


def _parse_line(line: str) -> UsageRecord | None:
    return parse_line(line, UsageRecord.from_dict, "usage line")
