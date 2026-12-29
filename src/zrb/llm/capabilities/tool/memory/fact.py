"""The fact write path: validate, merge with the stored fact, and cap the core.

A fact is a claim about one subject, and re-using its id revises it. Every write
is a merge — an argument left out keeps its stored value — and a write that would
push the rendered core past its cap is refused with the core as it stands, so
nothing is written that the prompt could not carry.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TypeVar

from zrb.config.config import CFG
from zrb.llm.capabilities.tool.memory.common import run_locked_write
from zrb.llm.contracts.memory import render, store
from zrb.llm.contracts.memory.model import (
    GLOBAL_SCOPE,
    KIND_FACT,
    KIND_LEARNING,
    KIND_LOOP,
    STATUS_ACTIVE,
    Fact,
    body_error,
    claim_error,
    cue_error,
    evidence_error,
    id_error,
    injection_reason,
    is_date_shaped,
    normalize_names,
    normalize_scope,
    normalize_when,
    scope_error,
    until_error,
    when_error,
)
from zrb.llm.contracts.memory.scope import is_scope_inherited, resolve_active_scope


def write_fact(
    fact_id: str,
    claim: str,
    kind: str | None,
    pin: bool | None,
    tags: list[str] | None,
    cues: list[str] | None,
    closed_set: bool | None,
    applies_when: str | None,
    source: str | None,
    evidence: str | None,
    body: str | None,
    scope: str | None = None,
    *,
    when: list[str] | None = None,
    until: str | None = None,
) -> str:
    """Write a fact or a loop, merging it with the one the id already names."""
    if is_date_shaped(fact_id):
        return (
            f"`{fact_id}` is written as a date, and a date names a diary entry. "
            "[SYSTEM SUGGESTION]: pass kind='diary' for a real day, or choose the "
            "subject an id would name for a fact. Nothing was written."
        )
    for problem in (
        id_error(fact_id),
        claim_error(claim),
        body_error(body, kind or KIND_FACT),
        evidence_error(evidence),
        scope_error(scope) if scope is not None else None,
        when_error(when),
        until_error(until),
    ):
        if problem:
            return f"{problem} [SYSTEM SUGGESTION]: nothing was written."
    return run_locked_write(
        lambda: _write_fact_locked(
            fact_id,
            claim,
            kind,
            pin,
            tags,
            cues,
            closed_set,
            applies_when,
            source,
            evidence,
            body,
            scope,
            when=when,
            until=until,
        )
    )


def _write_fact_locked(
    fact_id: str,
    claim: str,
    kind: str | None,
    pin: bool | None,
    tags: list[str] | None,
    cues: list[str] | None,
    closed_set: bool | None,
    applies_when: str | None,
    source: str | None,
    evidence: str | None,
    body: str | None,
    scope: str | None = None,
    *,
    when: list[str] | None = None,
    until: str | None = None,
) -> str:
    # Read under the lock: two sessions revising one subject must not each read
    # the old claim.
    old = store.load_fact(fact_id, include_retired=True)
    evidence_problem = _evidence_kind_error(kind, old, evidence)
    if evidence_problem:
        return evidence_problem
    fact = _merge_fact(
        old,
        fact_id,
        claim,
        kind,
        pin,
        tags,
        cues,
        closed_set,
        applies_when,
        source,
        evidence,
        body,
        scope,
        when=when,
        until=until,
    )
    schedule_problem = _schedule_kind_error(fact)
    if schedule_problem:
        return schedule_problem
    # Checked on the merge, not on the call: a revision that keeps its stored cues
    # and shortens its claim is judged as the file it will become, and a claim that
    # starts counting without listing its names cannot slip past on a partial
    # argument list.
    problem = cue_error(fact.cues, fact.closed_set, fact.claim)
    if problem:
        return f"{problem} [SYSTEM SUGGESTION]: nothing was written."
    fact.updated = store.now()
    active = _collect_active_facts(fact)
    occupied = (fact.pin or fact.kind == KIND_LOOP) and injection_reason(
        fact.claim
    ) is None
    limit = CFG.LLM_MEMORY_CORE_MAX_CHARS
    today_day = store.today()
    active_scope = resolve_active_scope()
    target_scope = (
        active_scope if is_scope_inherited(fact.scope, active_scope) else fact.scope
    )
    scoped_active = _facts_in_scope(active, target_scope)
    # Enforce the cap on *fact*'s own tier at widest loop age (excluding
    # already-expired `until` claims as of today) without inspecting rotating
    # CoreView.hidden. Core memory is projected dynamically at runtime rather
    # than persisted to disk, so concurrent sessions never overwrite each other.
    measured, tier_limit = _measure_tier_budget(
        fact, scoped_active, target_scope, limit, today_day
    )
    if occupied and measured > tier_limit:
        return _core_overflow_refusal(fact, measured, tier_limit, target_scope)
    projected_len = len(
        render.render_scoped_core_view(
            scoped_active, limit, today_day, target_scope
        ).text
    )
    store.save_fact(fact)
    store.git_commit(f"remember: {fact.id}")
    return _describe_write(fact, projected_len, active_scope)


def _merge_fact(
    old: Fact | None,
    fact_id: str,
    claim: str,
    kind: str | None,
    pin: bool | None,
    tags: list[str] | None,
    cues: list[str] | None,
    closed_set: bool | None,
    applies_when: str | None,
    source: str | None,
    evidence: str | None,
    body: str | None,
    scope: str | None = None,
    *,
    when: list[str] | None = None,
    until: str | None = None,
) -> Fact:
    """*old* with this call's fields applied; an omitted argument keeps its value.

    `kind` is one of them: a revision that does not repeat `kind="loop"` leaves a
    loop a loop. Only a new subject takes the default.

    Re-remembering a retired fact revives it: the subject is true again, and the
    reason it was retired survives in git rather than blocking the new claim.
    """
    base = old or Fact(id=fact_id, claim=claim)
    resolved_kind = kind or base.kind
    return Fact(
        id=fact_id,
        claim=claim,
        kind=resolved_kind,
        scope=_pick_mapped(base.scope, scope, normalize_scope),
        status=STATUS_ACTIVE,
        pin=_pick(base.pin, pin),
        tags=_pick_mapped(base.tags, tags, _clean_tags),
        cues=_pick_mapped(base.cues, cues, normalize_names),
        closed_set=_pick(base.closed_set, closed_set),
        applies_when=_pick_mapped(base.applies_when, applies_when, str.strip),
        when=_pick_mapped(base.when, when, normalize_when),
        until=_pick_mapped(base.until, until, str.strip),
        source=_pick_mapped(base.source, source, str.strip),
        evidence=_resolve_evidence(resolved_kind, base.evidence, evidence),
        updated=base.updated,
        body=_pick(base.body, body),
    )


def _schedule_kind_error(fact: Fact) -> str | None:
    if not fact.when:
        return None
    if fact.pin or fact.kind == KIND_LOOP:
        return (
            "`when` schedules an unpinned fact or learning into `## Active Today` "
            "and cannot be combined with `pin=True` or `kind='loop'`. [SYSTEM "
            "SUGGESTION]: nothing was written — pass `pin=False` with `kind='fact'` "
            "or `'learning'`, or pass `when=[]` to clear the schedule."
        )
    return None


def _evidence_kind_error(
    kind: str | None, old: Fact | None, evidence: str | None
) -> str | None:
    if evidence is None:
        return None
    resolved_kind = kind or (old.kind if old is not None else KIND_FACT)
    if resolved_kind == KIND_LEARNING:
        return None
    return (
        "`evidence` belongs to a learning: it names the encounters that "
        "earned a way of working, and a fact was told or seen once. [SYSTEM "
        "SUGGESTION]: nothing was written — drop `evidence`, or write this as "
        "kind='learning'."
    )


def _resolve_evidence(
    resolved_kind: str, base_evidence: str, evidence: str | None
) -> str:
    if resolved_kind != KIND_LEARNING:
        return ""
    return base_evidence if evidence is None else evidence.strip()


def _clean_tags(tags: list[str]) -> tuple[str, ...]:
    return tuple(tag.strip() for tag in tags if tag)


_T = TypeVar("_T")
_U = TypeVar("_U")


def _pick(default: _T, value: _T | None) -> _T:
    return default if value is None else value


def _pick_mapped(default: _T, value: _U | None, transform: Callable[[_U], _T]) -> _T:
    return default if value is None else transform(value)


def _collect_active_facts(fact: Fact) -> list[Fact]:
    others = [item for item in store.load_facts() if item.id != fact.id]
    return [*others, fact] if fact.is_active else others


def _facts_in_scope(facts: list[Fact], target_scope: str) -> list[Fact]:
    return [item for item in facts if is_scope_inherited(item.scope, target_scope)]


def _measure_tier_budget(
    fact: Fact,
    scoped_active: list[Fact],
    target_scope: str,
    limit: int,
    as_of_day: str = "",
) -> tuple[int, int]:
    """Return ``(measured_chars, tier_limit)`` for *fact*'s own core tier."""
    if target_scope == GLOBAL_SCOPE:
        return len(render.render_widest_core(scoped_active, as_of_day=as_of_day)), limit
    global_facts = [
        f for f in scoped_active if normalize_scope(f.scope) == GLOBAL_SCOPE
    ]
    project_facts = [
        f for f in scoped_active if normalize_scope(f.scope) != GLOBAL_SCOPE
    ]
    always_h = f"{render.ALWAYS_HEADING} — {target_scope}"
    loops_h = f"{render.LOOPS_HEADING} — {target_scope}"
    global_text = render.render_widest_core(global_facts, as_of_day=as_of_day)
    project_text = render.render_widest_core(
        project_facts,
        as_of_day=as_of_day,
        always_heading=always_h,
        loops_heading=loops_h,
    )
    is_global = normalize_scope(fact.scope) == GLOBAL_SCOPE
    if global_text and project_text:
        usable = max(0, limit - 2)
        half = usable // 2
        if is_global:
            return len(global_text), half
        return len(project_text), usable - half
    return (len(global_text) if is_global else len(project_text)), limit


def _core_overflow_refusal(
    fact: Fact,
    measured: int,
    tier_limit: int,
    target_scope: str = GLOBAL_SCOPE,
) -> str:
    """The refusal: what did not fit, by how much, and what to do about it."""
    limit = CFG.LLM_MEMORY_CORE_MAX_CHARS
    previous = render.render_scoped_core_view(
        store.load_facts(), limit, store.today(), target_scope
    ).text
    deficit = measured - tier_limit
    return (
        f"[SYSTEM SUGGESTION]: adding `{fact.id}` brings the memory core to "
        f"{measured}/{tier_limit} characters with every open loop's age marker at "
        f"the width it will reach, {deficit} over. Nothing was written. "
        "Free the room first — `forget(<id>, 'stale')` for a claim that no longer "
        "holds, or `remember(<id>, pin=False)` for one that need not be resident — "
        "then record this again. The cap is checked only on the result.\n"
        f"current core:\n{previous or '(the core is empty)'}"
    )


def _describe_write(
    fact: Fact, core_chars: int, active_scope: str = GLOBAL_SCOPE
) -> str:
    """The reply: where the claim landed, and whether the core will carry it.

    A claim the block reads as an instruction is stored and left out of it, so
    saying "in the core" of that one would promise a line the next turn never
    sees. Likewise, a pinned claim or loop written for a scope not inherited by
    the current session is stored for that scope rather than placed in the
    current session's core.
    """
    if injection_reason(fact.claim) is not None:
        where = "reachable by search, withheld from the core"
    elif fact.pin or fact.kind == KIND_LOOP:
        if is_scope_inherited(fact.scope, active_scope):
            where = "in the core"
        else:
            where = (
                f"stored for scope {fact.scope}, not in the current core "
                f"({active_scope})"
            )
    else:
        where = "reachable by search"
    return (
        f"Remembered {fact.id} ({where}; core {core_chars}/"
        f"{CFG.LLM_MEMORY_CORE_MAX_CHARS} characters)."
    )
