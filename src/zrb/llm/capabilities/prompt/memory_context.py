"""The `<memory>` block, and the small diff a later turn sees.

Two layers, both on the *user* turn rather than the system prompt: the core
changes whenever the agent learns, and a mutable block in the cached prefix
invalidates that cache on every write.

* **The block** — the core and `## Recent`, on a conversation's first turn and
  again after a compaction.
* **The delta** — facts written or revised since that block went in, because a
  core emitted once cannot show a claim recorded at turn four. This is what keeps
  a session from answering as though it had never recorded what it just recorded.

The session's start is written to disk when the block is rendered, keyed by the
owning conversation. A web runner that builds every message in a fresh process
therefore still finds the start its own conversation wrote. The state and the
loop-rotation cursor live in `memory_context_state` and `memory_context_rotation`.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace

from zrb.config.config import CFG
from zrb.llm.capabilities.prompt.memory_context_rotation import (
    advance_rotation,
    build_core_offsets,
    count_tier_loops,
    read_rotation_offset,
)
from zrb.llm.capabilities.prompt.memory_context_state import (
    SessionState,
    add_shown_claim_ids,
    read_session_state,
    read_shown_claim_ids,
    record_block_baseline,
    remove_shown_claim_ids,
    write_session_state,
)
from zrb.llm.contracts.memory import delta, paths, render, store
from zrb.llm.contracts.memory.model import GLOBAL_SCOPE, Fact, normalize_scope
from zrb.llm.contracts.memory.scope import resolve_active_scope


def is_memory_on() -> bool:
    return bool(CFG.LLM_MEMORY_ENABLED)


def render_memory_block(record: bool = True, *, cwd: str | None = None) -> str | None:
    """The injected block, or ``None`` when there is nothing to remember yet.

    *record* writes the state a later delta diffs against. It is off for a copy
    that is not shown to this conversation's reader yet: a sub-agent's, or a
    compaction's, which `reset_shown_after_compaction` records once the summary
    is in.
    """
    if not is_memory_on():
        return None
    try:
        store_root = paths.prepare()
        facts = store.load_facts(include_bodies=False)
    except OSError:
        # An unwritable store is reported by the tools that write to it; a first
        # turn must not fail because a directory could not be created.
        return None
    today_day = store.today()
    active_scope = normalize_scope(resolve_active_scope(cwd))
    today_entry = store.load_diary(today_day, include_retired=False)
    global_offset = read_rotation_offset()
    project_offset = read_rotation_offset(active_scope)
    view = _render_core_view(
        facts, today_day, active_scope, global_offset, project_offset
    )
    v1_layout = paths.is_v1_layout()
    recent = _render_recent(today_day, today_entry, active_scope, v1_layout=v1_layout)
    if record:
        _record_rendered_block(
            facts, view, today_entry, active_scope, global_offset, project_offset
        )
    if not view.text.strip() and not recent.strip():
        return None
    # The block carries its own address and budget: it tells the model to read
    # `facts/<id>.md`, and a relative path with no root is one it cannot open.
    return render.compose_memory(
        view.text,
        recent,
        store_root,
        render.block_budget(view),
        render.render_window_note(view),
        v1_layout=v1_layout,
    )


def render_memory_delta(*, cwd: str | None = None) -> str | None:
    """Changes and removals since the block went in, or ``None`` when neither."""
    if not is_memory_on():
        return None
    state = read_session_state()
    if state is None:
        # No baseline: this turn is a first turn too (a resumed conversation, or
        # one whose state was never written), so it gets the block.
        return render_memory_block(cwd=cwd)
    today_day = store.today()
    # Retired included: this is the path that has to be able to report a forget.
    today_entry = store.load_diary(today_day, include_retired=True)
    try:
        facts = store.load_facts(include_retired=True, include_bodies=False)
    except OSError:
        return None
    plan = delta.plan_delta(
        facts,
        state.known,
        state.shown,
        today_entry,
        state.diary,
        active_scope=resolve_active_scope(cwd),
        today=today_day,
    )
    write_session_state(_advance_state(state, plan))
    return plan.text or None


def reset_shown_after_compaction(
    block_carried: bool = True, *, cwd: str | None = None
) -> None:
    """A compaction dropped the messages that showed claims: forget them.

    `shown` becomes the claims the carried block's core states, or nothing when
    the summary's cap left the block out. A claim recalled before the compaction
    is gone with its messages, so a cue may offer it again. The cost of being
    wrong here is one claim shown twice; keeping the old list would hide a claim
    the model no longer has, for the rest of the session.
    """
    if not is_memory_on():
        return
    try:
        facts = store.load_facts(include_bodies=False)
    except OSError:
        return
    today_day = store.today()
    active_scope = normalize_scope(resolve_active_scope(cwd))
    today_entry = store.load_diary(today_day, include_retired=False)
    core_ids: Sequence[str] = ()
    core_offsets = None
    if block_carried:
        global_offset = read_rotation_offset()
        project_offset = read_rotation_offset(active_scope)
        core_ids = _render_core_view(
            facts, today_day, active_scope, global_offset, project_offset
        ).shown_ids
        core_offsets = build_core_offsets(active_scope, global_offset, project_offset)
    record_block_baseline(
        facts,
        core_ids,
        today_entry,
        keep_shown=False,
        active_scope=active_scope,
        core_offsets=core_offsets,
    )


def get_core_claims(*, cwd: str | None = None) -> frozenset[str]:
    """The claim ids this turn's core carries — or would carry, once rendered.

    The block is written after the hooks run, so a conversation's first turn has
    no `shown` list yet. A cue that asks only for what was already shown would
    then offer a pinned claim that the core is about to state a few lines later.
    Reading the store directly closes that window without depending on order.
    Once this session's block has been rendered, returns the session's recorded
    core claims so a post-render loop-rotation advance never suppresses unshown
    loops belonging to the next session's window.
    """
    active_scope = normalize_scope(resolve_active_scope(cwd))
    state = read_session_state()
    if (
        state is not None
        and state.core_ids is not None
        and state.core_scope == active_scope
    ):
        return frozenset(state.core_ids)
    try:
        facts = store.load_facts(include_bodies=False)
    except OSError:
        return frozenset()
    recorded = state.core_offsets if state is not None else None
    view = _render_core_view(
        facts,
        store.today(),
        active_scope,
        _recorded_or_current_offset(recorded, GLOBAL_SCOPE),
        _recorded_or_current_offset(recorded, active_scope),
    )
    return frozenset(view.shown_ids)


def shown_claim_ids() -> frozenset[str]:
    """The claim ids this conversation has already put in front of the model.

    Written by whichever layer showed them — the block, the delta, or a recall —
    so "already shown" is one fact about the conversation rather than one per
    caller. An empty store, or a store whose state was never written, reads as
    nothing shown: the next claim is worth surfacing until something says it was.
    """
    return read_shown_claim_ids()


def note_claims_shown(claim_ids: "list[str]") -> None:
    """Record claims shown outside the block, so a later turn does not repeat them.

    The same list the block writes, and for the same reason: a claim the model
    has been given is not news. A recalled claim that is retired afterwards then
    earns its "Forget this claim" line, which is right — the model had it.
    """
    add_shown_claim_ids(claim_ids)


def unnote_claims_shown(claim_ids: Sequence[str]) -> None:
    """Remove claims from `shown` when a pending delivery was cancelled before reaching the model."""
    remove_shown_claim_ids(claim_ids)


def _render_core_view(
    facts: Sequence[Fact],
    today_day: str,
    active_scope: str,
    global_offset: int,
    project_offset: int,
) -> render.CoreView:
    return render.render_scoped_core_view(
        facts,
        CFG.LLM_MEMORY_CORE_MAX_CHARS,
        today_day,
        active_scope=active_scope,
        global_offset=global_offset,
        project_offset=project_offset,
    )


def _record_rendered_block(
    facts: Sequence[Fact],
    view: render.CoreView,
    today_entry,
    active_scope: str,
    global_offset: int,
    project_offset: int,
) -> None:
    record_block_baseline(
        facts,
        view.shown_ids,
        today_entry,
        active_scope=active_scope,
        core_offsets=build_core_offsets(active_scope, global_offset, project_offset),
    )
    # Advance only on a block this conversation keeps: a copy rendered for a
    # sub-agent or a compaction is not another session's turn, and moving the
    # cursor on it would skip a window nobody read.
    global_counts, project_counts = count_tier_loops(view)
    advance_rotation(global_counts, active_scope, project_counts)


def _advance_state(state: SessionState, plan: delta.DeltaPlan) -> SessionState:
    """The baseline after *plan*: advanced only by what the delta actually said.

    A fact left out by the three-line cap stays unseen and appears next turn. With
    no text, only today's diary key may have advanced.
    """
    if not plan.text:
        return replace(state, diary=plan.diary_key)
    emitted_ids = [render.id_of(key) for key in plan.emitted]
    replaced = set(plan.forgotten) | set(emitted_ids)
    kept = [key for key in state.known if render.id_of(key) not in replaced]
    still_shown = [fact_id for fact_id in state.shown if fact_id not in plan.forgotten]
    return replace(
        state,
        known=kept + list(plan.emitted),
        shown=still_shown + [item for item in emitted_ids if item not in still_shown],
        diary=plan.diary_key,
    )


def _recorded_or_current_offset(recorded: dict[str, int] | None, scope: str) -> int:
    if recorded is not None and scope in recorded:
        return recorded[scope]
    return read_rotation_offset(scope)


def _render_recent(
    today_day: str, today_entry, active_scope: str, *, v1_layout: bool = False
) -> str:
    handover_diary, handover_scope, handover_text = store.latest_scoped_handover(
        today_day, active_scope
    )
    return render.cut_lines(
        render.render_recent(
            handover_diary,
            today_entry,
            store.recent_log_lines(
                CFG.LLM_MEMORY_RECENT_LOG_LINES, active_scope=active_scope
            ),
            previous_entry=store.latest_diary_before(today_day),
            week_note=store.latest_week_note(today_day),
            year_note=store.latest_year_note(today_day),
            handover_scope=handover_scope,
            handover_text=handover_text,
            v1_layout=v1_layout,
        ),
        CFG.LLM_MEMORY_RECENT_MAX_CHARS,
    )
