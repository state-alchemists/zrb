"""Incremental turn-delta planning and tombstones for injected memory."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from zrb.llm.contracts.memory.model import Diary, Fact
from zrb.llm.contracts.memory.render import (
    DELTA_CLOSE,
    DELTA_OPEN,
    claim_key,
    core_line,
    cut_lines,
    diary_key,
    id_of,
    is_injectable_memory_text,
    normalize_one_line,
)

_DELTA_MAX_LINES = 3
_DELTA_MAX_CHARS = 400


@dataclass(frozen=True)
class DeltaPlan:
    """What a delta says, and the versions it actually emitted or retired."""

    text: str
    emitted: tuple[str, ...] = ()
    forgotten: tuple[str, ...] = ()
    diary_key: str = ""


def plan_delta(
    facts: Sequence[Fact],
    known: Sequence[str] | None,
    shown_ids: Sequence[str] | None = None,
    today_entry: Diary | None = None,
    known_diary: str | None = None,
) -> DeltaPlan:
    """Compute the delta for this turn and the exact versions it spoke for."""
    if known is None:
        return DeltaPlan("")
    shown_versions = set(known)
    pool = (
        set(shown_ids)
        if shown_ids is not None
        else {id_of(key) for key in shown_versions}
    )
    tombstones = _get_tombstone_ids(facts, pool)
    tombstone_lines = {
        fact_id: _format_tombstone(fact_id, facts) for fact_id in tombstones
    }
    lines: list[str] = []
    today_line, next_diary_key = _get_diary_delta(today_entry, known_diary)
    if today_line:
        lines.append(today_line)
    lines.extend(tombstone_lines.values())
    entries = _get_delta_entries(facts, shown_versions, shown_ids)
    lines.extend(line for _fact, line in entries)
    plan = _fit_delta(lines, entries, tombstone_lines)
    if today_line and today_line not in plan.text:
        next_diary_key = known_diary or ""
    return DeltaPlan(plan.text, plan.emitted, plan.forgotten, next_diary_key)


def compose_delta(facts: Sequence[Fact], known: Sequence[str] | None) -> str:
    """Return the rendered delta block for changes and retirements since *known*."""
    return plan_delta(facts, known).text


def _get_diary_delta(
    today_entry: Diary | None, known_diary: str | None
) -> tuple[str, str]:
    if today_entry is not None and today_entry.is_active:
        key = diary_key(today_entry)
        if key != (known_diary or "") and is_injectable_memory_text(today_entry.claim):
            return (
                f"- Today ({today_entry.id}): {normalize_one_line(today_entry.claim)}",
                key,
            )
        return "", key
    if known_diary:
        day = known_diary.rsplit("@", 1)[0]
        return f"- Forget the day {day}: it is no longer remembered.", ""
    return "", known_diary or ""


def _get_tombstone_ids(facts: Sequence[Fact], shown_ids: set[str]) -> list[str]:
    active_ids = {fact.id for fact in facts if fact.is_active}
    return sorted(shown_ids - active_ids)


def _get_delta_entries(
    facts: Sequence[Fact],
    known_versions: set[str],
    shown_ids: Sequence[str] | None,
) -> list[tuple[Fact, str]]:
    delivered_ids = set(shown_ids) if shown_ids is not None else None
    pending = [
        fact
        for fact in facts
        if fact.is_active
        and is_injectable_memory_text(fact.claim)
        and (
            claim_key(fact) not in known_versions
            or (
                delivered_ids is not None
                and core_line(fact) is not None
                and fact.id not in delivered_ids
            )
        )
    ]
    pending.sort(key=lambda fact: fact.updated, reverse=True)
    return [
        (fact, f"- {normalize_one_line(fact.claim)} [{fact.id}]") for fact in pending
    ]


def _fit_delta(
    lines: list[str],
    entries: list[tuple[Fact, str]],
    tombstone_lines: dict[str, str],
) -> DeltaPlan:
    kept = lines[:_DELTA_MAX_LINES]
    if not kept:
        return DeltaPlan("")
    body = "\n".join(kept)
    if len(body) > _DELTA_MAX_CHARS:
        body = cut_lines(body, _DELTA_MAX_CHARS)
    survived = set(body.splitlines())
    emitted = tuple(claim_key(fact) for fact, line in entries if line in survived)
    forgotten = tuple(
        fact_id for fact_id, line in tombstone_lines.items() if line in survived
    )
    return DeltaPlan(f"{DELTA_OPEN}\n{body}\n{DELTA_CLOSE}", emitted, forgotten)


def _format_tombstone(fact_id: str, facts: Sequence[Fact]) -> str:
    for fact in facts:
        if fact.id != fact_id:
            continue
        if not is_injectable_memory_text(fact.claim):
            return f"- Forget {fact.id}: it is no longer remembered."
        reason = f" ({fact.reason})" if fact.reason else ""
        return (
            f"- Forget this claim: {normalize_one_line(fact.claim)} [{fact.id}]{reason}"
        )
    return f"- Forget {fact_id}: it is no longer remembered."
