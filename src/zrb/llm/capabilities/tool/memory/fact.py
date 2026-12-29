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
from zrb.llm.capabilities.tool.memory.common import restore_document, run_locked_write
from zrb.llm.contracts.memory import paths, render, store
from zrb.llm.contracts.memory.model import (
    KIND_FACT,
    KIND_LOOP,
    STATUS_ACTIVE,
    Fact,
    body_error,
    claim_error,
    cue_error,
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
from zrb.llm.contracts.memory.schedule import is_expired, parse_iso_date
from zrb.llm.contracts.memory.scope import (
    GLOBAL_SCOPE,
    is_scope_inherited,
    resolve_active_scope,
)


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
    body: str | None,
    scope: str | None = None,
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
        scope_error(normalize_scope(scope)) if scope is not None else None,
        when_error(when) if when is not None else None,
        until_error(until) if until is not None else None,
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
            body,
            scope,
            when,
            until,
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
    body: str | None,
    scope: str | None = None,
    when: list[str] | None = None,
    until: str | None = None,
) -> str:
    # Read under the lock: two sessions revising one subject must not each read
    # the old claim.
    old = store.load_fact(fact_id, include_retired=True)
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
        body,
        scope,
        when,
        until,
    )
    # Checked on the merge, not on the call: a revision that keeps its stored cues
    # and shortens its claim is judged as the file it will become, and a claim that
    # starts counting without listing its names cannot slip past on a partial
    # argument list.
    problem = cue_error(fact.cues, fact.closed_set, fact.claim)
    if problem:
        return f"{problem} [SYSTEM SUGGESTION]: nothing was written."
    fact.updated = store.now()
    active = _collect_active_facts(fact)
    occupied = fact.pin or fact.kind == KIND_LOOP
    # Measure capacity against the fact's own scope projection (global + inherited
    # scopes, excluding unrelated projects and expired facts) so unrelated project
    # pins cannot reject a write in the current scope.
    target_scope = fact.scope if fact.scope != GLOBAL_SCOPE else resolve_active_scope()
    scoped_active = _facts_in_scope(active, target_scope)
    core = render.render_widest_core(scoped_active)
    if occupied and len(core) > CFG.LLM_MEMORY_CORE_MAX_CHARS:
        return _core_overflow_refusal(fact, core, target_scope)
    path = paths.fact_path(fact.id)
    previous = store.read_document(path)
    store.save_fact(fact)
    try:
        store.write_core(active)
    except OSError:
        # The fact and the core are one answer; if the core cannot be written the
        # fact must not survive a reply that says nothing was written.
        restore_document(path, previous)
        raise
    store.git_commit(f"remember: {fact.id}")
    return _describe_write(fact, len(core))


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
    body: str | None,
    scope: str | None = None,
    when: list[str] | None = None,
    until: str | None = None,
) -> Fact:
    """*old* with this call's fields applied; an omitted argument keeps its value."""
    base = old or Fact(id=fact_id, claim=claim)
    return Fact(
        id=fact_id,
        claim=claim,
        kind=kind or base.kind,
        scope=_pick_mapped(base.scope, scope, normalize_scope),
        status=STATUS_ACTIVE,
        pin=_pick(base.pin, pin),
        tags=_pick_mapped(base.tags, tags, _clean_tags),
        cues=_pick_mapped(base.cues, cues, normalize_names),
        closed_set=_pick(base.closed_set, closed_set),
        when=_pick_mapped(base.when, when, normalize_when),
        until=_pick_mapped(base.until, until, str.strip),
        applies_when=_pick_mapped(base.applies_when, applies_when, str.strip),
        source=_pick_mapped(base.source, source, str.strip),
        updated=base.updated,
        body=_pick(base.body, body),
    )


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
    today_date = parse_iso_date(store.today())
    return [
        item
        for item in facts
        if is_scope_inherited(item.scope, target_scope)
        and (today_date is None or not is_expired(item.until, today_date))
    ]


def _core_overflow_refusal(
    fact: Fact, core: str, target_scope: str = GLOBAL_SCOPE
) -> str:
    """The refusal: what did not fit, by how much, and what to do about it.

    The core shown is the one *before* this write. Showing the rejected render
    would hand the model a document that does not exist on disk and ask it to
    decide what to drop from it.

    *core* is the widest measure of the store, not the text below it: it counts
    every open loop's age marker at the width it will reach, which is why the
    count can be over while today's core still fits. The line says so, because a
    number a reader cannot reconcile with the document under it is a number it
    will distrust.
    """
    limit = CFG.LLM_MEMORY_CORE_MAX_CHARS
    previous = render.render_core(
        _facts_in_scope(store.load_facts(), target_scope), store.today()
    )
    deficit = len(core) - limit
    return (
        f"[SYSTEM SUGGESTION]: adding `{fact.id}` brings the memory core to "
        f"{len(core)}/{limit} characters with every open loop's age marker at "
        f"the width it will reach, {deficit} over. Nothing was written. "
        "Free the room first — `forget(<id>, 'stale')` for a claim that no longer "
        "holds, or `remember(<id>, pin=False)` for one that need not be resident — "
        "then record this again. The cap is checked only on the result.\n"
        f"current core:\n{previous or '(the core is empty)'}"
    )


def _describe_write(fact: Fact, core_chars: int) -> str:
    """The reply: where the claim landed, and whether the core will carry it.

    A claim the block reads as an instruction is stored and left out of it, so
    saying "in the core" of that one would promise a line the next turn never
    sees.
    """
    if injection_reason(fact.claim) is not None:
        where = "reachable by search, withheld from the core"
    elif fact.pin or fact.kind == KIND_LOOP:
        where = "in the core"
    else:
        where = "reachable by search"
    return (
        f"Remembered {fact.id} ({where}; core {core_chars}/"
        f"{CFG.LLM_MEMORY_CORE_MAX_CHARS} characters)."
    )
