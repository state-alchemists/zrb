"""The fact write path: validate, merge with the stored fact, and cap the core.

A fact is a claim about one subject, and re-using its id revises it. Every write
is a merge — an argument left out keeps its stored value — and a write that would
push the rendered core past its cap is refused with the core as it stands, so
nothing is written that the prompt could not carry.
"""

from __future__ import annotations

from zrb.config.config import CFG
from zrb.llm.capabilities.tool.memory.common import restore_document, run_locked_write
from zrb.llm.contracts.memory import duplicates, paths, render, store
from zrb.llm.contracts.memory.model import (
    KIND_FACT,
    KIND_LOOP,
    STATUS_ACTIVE,
    Fact,
    body_error,
    claim_error,
    cue_error,
    id_error,
    is_date_shaped,
    normalize_names,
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
    )
    # Checked on the merge, not on the call: a revision that keeps its stored cues
    # and shortens its claim is judged as the file it will become, and a claim that
    # starts counting without listing its names cannot slip past on a partial
    # argument list.
    problem = cue_error(fact.cues, fact.closed_set, fact.claim)
    if problem:
        return f"{problem} [SYSTEM SUGGESTION]: nothing was written."
    # The id is the only deduplication this store had: a writer that chose a
    # second id for a belief it already wrote got a second file, and the core
    # paid for it twice. A write under an id the store already holds is a
    # revision and is never a duplicate — unless that id is retired, because a
    # revival puts the belief back in the core beside whatever else says it.
    if old is None or not old.is_active:
        twin = duplicates.find_duplicate(fact.claim, store.load_facts())
        if twin is not None and twin.id != fact.id:
            return _duplicate_refusal(twin)
    fact.updated = store.now()
    active = _collect_active_facts(fact)
    occupied = fact.pin or fact.kind == KIND_LOOP
    # Capped on the widest render, not today's: a claim only grows a date marker
    # with age, so room kept now is still there when it has one. `write_core`
    # still writes the day-free copy: the file records the claim, the block
    # reports its age.
    core = render.render_widest_core(active)
    if occupied and len(core) > CFG.LLM_MEMORY_CORE_MAX_CHARS:
        return _core_overflow_refusal(fact, core)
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
) -> Fact:
    """*old* with this call's fields applied; an omitted argument keeps its value.

    `kind` is one of them: a revision that does not repeat `kind="loop"` leaves a
    loop a loop. Only a new subject takes the default.

    Re-remembering a retired fact revives it: the subject is true again, and the
    reason it was retired survives in git rather than blocking the new claim.
    """
    base = old or Fact(id=fact_id, claim=claim)
    return Fact(
        id=fact_id,
        claim=claim,
        kind=kind or base.kind,
        status=STATUS_ACTIVE,
        pin=base.pin if pin is None else pin,
        tags=base.tags if tags is None else tuple(tag.strip() for tag in tags if tag),
        cues=base.cues if cues is None else normalize_names(cues),
        closed_set=base.closed_set if closed_set is None else closed_set,
        applies_when=(
            base.applies_when if applies_when is None else applies_when.strip()
        ),
        source=base.source if source is None else source.strip(),
        updated=base.updated,
        body=base.body if body is None else body,
    )


def _collect_active_facts(fact: Fact) -> list[Fact]:
    others = [item for item in store.load_facts() if item.id != fact.id]
    return [*others, fact] if fact.is_active else others


def _duplicate_refusal(twin: Fact) -> str:
    """The refusal: the id that already says it, and the two ways out.

    The stored claim is quoted rather than summarised. The writer has to judge
    whether this is the same belief or a near miss, and a paraphrase would hide
    exactly the words it needs to compare.
    """
    return (
        f"`{twin.id}` already says this: ``{twin.claim}``. "
        f"[SYSTEM SUGGESTION]: remember `{twin.id}` to revise that claim, or say "
        "what is different about this one. Nothing was written."
    )


def _core_overflow_refusal(fact: Fact, core: str) -> str:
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
    previous = render.render_core(store.load_facts(), store.today())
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
    where = (
        "in the core" if fact.pin or fact.kind == KIND_LOOP else "reachable by search"
    )
    return (
        f"Remembered {fact.id} ({where}; core {core_chars}/"
        f"{CFG.LLM_MEMORY_CORE_MAX_CHARS} characters)."
    )
