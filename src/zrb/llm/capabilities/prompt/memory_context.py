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
therefore still finds the start its own conversation wrote, while a CLI run with
no conversation identity is keyed by its process, so this run's first turn starts
the clock instead of inheriting the last run's.
"""

from __future__ import annotations

import json
import os
from datetime import datetime

from zrb.config.config import CFG
from zrb.llm.contracts.memory import delta, paths, render, store
from zrb.llm.contracts.memory.model import Fact
from zrb.llm.contracts.memory.scope import is_scope_inherited, resolve_active_scope
from zrb.llm.contracts.shared.ambient_state import get_session_ownership_key
from zrb.util.owner_only import makedirs_owner_only, write_text_owner_only

# The process's own start, so two CLI runs in one directory are two sessions.
_PROCESS_START = datetime.now().replace(microsecond=0).isoformat()

# The fallback key `get_session_ownership_key` returns outside a chat run.
_FALLBACK_KEY = "default"

# Where the loop-rotation cursor lives in `.state/`. It is keyed by the store
# rather than the conversation: a rotation that restarted with every session
# would show the same first window forever, which is the failure it exists to fix.
_ROTATION_KEY = "loop-rotation"


def is_memory_on() -> bool:
    return bool(CFG.LLM_MEMORY_ENABLED)


def render_memory_block(record: bool = True) -> str | None:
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
        facts = store.load_facts()
    except OSError:
        # An unwritable store is reported by the tools that write to it; a first
        # turn must not fail because a directory could not be created.
        return None
    core_cap = CFG.LLM_MEMORY_CORE_MAX_CHARS
    today_day = store.today()
    active_scope = resolve_active_scope()
    today_entry = _visible_diary(
        store.load_diary(today_day, include_retired=False), active_scope
    )
    view = render.render_scoped_core_view(
        facts,
        core_cap,
        today_day,
        active_scope=active_scope,
        global_offset=_rotation_offset(),
    )
    core = view.text
    v1_layout = paths.is_v1_layout()
    recent = _render_recent(today_day, today_entry, active_scope, v1_layout=v1_layout)
    if record:
        _record_block_baseline(facts, core, today_day, today_entry)
        # Advance only on a block this conversation keeps. A copy rendered for a
        # sub-agent or a compaction is not another session's turn, and moving the
        # cursor on it would skip a window nobody read.
        _advance_rotation(len(view.shown), len(view.shown) + len(view.hidden))
    if not core.strip() and not recent.strip():
        return None
    # The block carries its own address and budget: it tells the model to read
    # `facts/<id>.md`, and a relative path with no root is one it cannot open.
    return render.compose_memory(
        core,
        recent,
        store_root,
        render.block_budget(view),
        render.render_window_note(view),
        v1_layout=v1_layout,
    )


def render_memory_delta() -> str | None:
    """Changes and removals since the block went in, or ``None`` when neither."""
    if not is_memory_on():
        return None
    state = _read_state()
    if state is None:
        # No baseline: this turn is a first turn too — a conversation resumed after
        # a restart, or one whose state was never written. It gets the block, which
        # also converts a notes directory the store has not read yet.
        return render_memory_block()
    known, shown, diary = state
    # Retired included: this is the path that has to be able to report a forget.
    today_entry = store.load_diary(store.today(), include_retired=True)
    try:
        facts = store.load_facts(include_retired=True)
    except OSError:
        return None
    plan = delta.plan_delta(
        facts,
        known,
        shown,
        today_entry,
        diary,
        active_scope=resolve_active_scope(),
    )
    if not plan.text:
        # Today's entry may still have advanced; keep the baseline current so it
        # is not re-emitted on the next turn.
        _write_state(known, shown, plan.diary_key)
        return None
    # Advance the baseline only by what this delta actually said: a fact left out
    # by the three-line cap stays unseen and appears on the next turn.
    emitted_ids = [render.id_of(key) for key in plan.emitted]
    replaced = set(plan.forgotten) | set(emitted_ids)
    kept = [key for key in known if render.id_of(key) not in replaced]
    still_shown = [fact_id for fact_id in shown if fact_id not in plan.forgotten]
    _write_state(
        kept + list(plan.emitted),
        still_shown + [item for item in emitted_ids if item not in still_shown],
        plan.diary_key,
    )
    return plan.text


def reset_shown_after_compaction(block_carried: bool = True) -> None:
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
        facts = store.load_facts()
    except OSError:
        return
    today_day = store.today()
    active_scope = resolve_active_scope()
    today_entry = _visible_diary(
        store.load_diary(today_day, include_retired=False), active_scope
    )
    core = render.render_scoped_core_view(
        facts,
        CFG.LLM_MEMORY_CORE_MAX_CHARS,
        today_day,
        active_scope=active_scope,
        global_offset=_rotation_offset(),
    ).text
    _record_block_baseline(
        facts, core if block_carried else "", today_day, today_entry, keep_shown=False
    )


def get_core_claims() -> frozenset[str]:
    """The claim ids this turn's core carries — or would carry, once rendered.

    The block is written after the hooks run, so a conversation's first turn has
    no `shown` list yet. A cue that asks only for what was already shown would
    then offer a pinned claim that the core is about to state a few lines later.
    Reading the store directly closes that window without depending on order.
    """
    try:
        facts = store.load_facts()
    except OSError:
        return frozenset()
    core_cap = CFG.LLM_MEMORY_CORE_MAX_CHARS
    today = store.today()
    core = render.render_scoped_core_view(
        facts,
        core_cap,
        today,
        active_scope=resolve_active_scope(),
        global_offset=_rotation_offset(),
    ).text
    return frozenset(_get_core_claim_ids(facts, set(core.splitlines()), today))


def shown_claim_ids() -> frozenset[str]:
    """The claim ids this conversation has already put in front of the model.

    Written by whichever layer showed them — the block, the delta, or a recall —
    so "already shown" is one fact about the conversation rather than one per
    caller. An empty store, or a store whose state was never written, reads as
    nothing shown: the next claim is worth surfacing until something says it was.
    """
    state = _read_state()
    return frozenset(state[1]) if state is not None else frozenset()


def note_claims_shown(claim_ids: "list[str]") -> None:
    """Record claims shown outside the block, so a later turn does not repeat them.

    The same list the block writes, and for the same reason: a claim the model
    has been given is not news. A recalled claim that is retired afterwards then
    earns its "Forget this claim" line, which is right — the model had it.
    """
    state = _read_state()
    # No state yet is a conversation's first turn, and the hooks run before the
    # block is written: starting from an empty baseline instead of returning keeps
    # the claim out of the next cue, and the block unions it in a moment later.
    known, shown, diary = state if state is not None else ([], [], "")
    added = [claim_id for claim_id in claim_ids if claim_id and claim_id not in shown]
    if added:
        _write_state(known, shown + added, diary)


def _visible_diary(entry, active_scope: str):
    if entry is None or not is_scope_inherited(entry.scope, active_scope):
        return None
    return entry


def _render_recent(
    today_day: str, today_entry, active_scope: str, *, v1_layout: bool = False
) -> str:
    handover_diary, handover_scope, handover_text = store.latest_scoped_handover(
        today_day, active_scope
    )
    visible_today = _visible_diary(today_entry, active_scope)
    visible_previous = store.latest_diary_before(today_day, active_scope=active_scope)
    return render.cut_lines(
        render.render_recent(
            handover_diary,
            visible_today,
            store.recent_log_lines(
                CFG.LLM_MEMORY_RECENT_LOG_LINES, active_scope=active_scope
            ),
            previous_entry=visible_previous,
            week_note=store.latest_week_note(today_day, active_scope=active_scope),
            year_note=store.latest_year_note(today_day, active_scope=active_scope),
            handover_scope=handover_scope,
            handover_text=handover_text,
            v1_layout=v1_layout,
        ),
        CFG.LLM_MEMORY_RECENT_MAX_CHARS,
    )


def _record_block_baseline(
    facts: "list[Fact]",
    core: str,
    today_day: str,
    today_entry,
    keep_shown: bool = True,
) -> None:
    """Write the state a later delta diffs against.

    The baseline is recorded whether or not the block has content. An empty
    store is a first turn too: without the record, a fact remembered during
    that turn has nothing to be "new" against, and the next turn shows nothing.

    Two facts are kept apart: `known` is the store as of this turn (so a delta
    reports changes, not the whole store), and `shown` is what the cap actually
    rendered (so "forget this claim" is only said about a claim the model was
    given). A migrated store larger than the cap stays reachable because its
    overflow is not in `shown`; an ordinary unpinned fact never earns a
    tombstone because it was never in the block either.

    The diary key is the version the block could show, so a day already retired
    leaves none. The delta's `Forget the day` is for a day the model was told
    about; recording a retired one here would announce a forget of a line the
    block had just printed, which contradicts the block beside it.
    """
    rendered = set(core.splitlines())
    core_ids = _get_core_claim_ids(facts, rendered, today_day)
    shown = _merge_shown_claim_ids(core_ids) if keep_shown else core_ids
    _write_state(
        [render.claim_key(fact) for fact in facts],
        shown,
        render.diary_key(today_entry),
    )


def _get_core_claim_ids(
    facts: "list[Fact]", rendered: "set[str]", today: str
) -> list[str]:
    """The ids whose core line survived the cap."""
    return [
        fact.id
        for fact in facts
        if (line := render.core_line(fact, today)) is not None and line in rendered
    ]


def _merge_shown_claim_ids(core_ids: list[str]) -> list[str]:
    """The core's claims plus whatever an earlier layer already showed.

    The block is written after the hooks have run, so a recall on this turn has
    already put a claim in front of the model and recorded it. Writing `shown`
    from the core alone would offer the same claim again on the next cue, and a
    claim retired after being shown would lose its "Forget this claim" line,
    because the tombstone is decided from this list.

    The state file is keyed by conversation, so the union cannot carry another
    session's claims into this one.
    """
    shown = list(core_ids)
    state = _read_state()
    if state is None:
        return shown
    for claim_id in state[1]:
        if claim_id not in shown:
            shown.append(claim_id)
    return shown


def _read_state() -> tuple[list[str], list[str], str] | None:
    try:
        with open(paths.state_path(_get_session_key()), encoding="utf-8") as f:
            payload = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    known = payload.get("known")
    if not isinstance(known, list):
        return None
    shown = payload.get("shown")
    # A state file without `shown` names its known ids only, so every fact the
    # store held counts as shown.
    if not isinstance(shown, list):
        shown = [render.id_of(item) for item in known if isinstance(item, str)]
    diary = payload.get("diary")
    return (
        [item for item in known if isinstance(item, str)],
        [item for item in shown if isinstance(item, str)],
        diary if isinstance(diary, str) else "",
    )


def _write_state(known, shown, diary_key: str = "") -> None:
    """Remember which versions the block knew, and which claims it showed.

    Versions, not a timestamp: a fact recorded in the same second as the block is
    neither before nor after by a clock, and a revised claim has to be shown
    again. Deduplicating by slug alone would freeze out every correction.
    """
    path = paths.state_path(_get_session_key())
    try:
        makedirs_owner_only(os.path.dirname(path))
        write_text_owner_only(
            path,
            json.dumps(
                {"known": list(known), "shown": list(shown), "diary": diary_key}
            ),
        )
    except OSError:
        # Without a record there is no delta, which costs a repeated claim in a
        # later turn. Failing the turn over it would cost the turn.
        pass


def _get_session_key() -> str:
    """The conversation's key, or this process's when there is no conversation."""
    key = get_session_ownership_key()
    if key == _FALLBACK_KEY:
        return f"{_FALLBACK_KEY}:{_PROCESS_START}"
    return key


def _rotation_offset() -> int:
    """Where the loop window starts, or ``0`` when nothing has rotated yet.

    A missing, unreadable or nonsensical cursor reads as zero: the cost of being
    wrong is that this block shows the first window again, and the cost of raising
    would be a turn that cannot start because a scratch file was truncated.
    """
    try:
        with open(paths.state_path(_ROTATION_KEY), encoding="utf-8") as f:
            payload = json.load(f)
    except (OSError, ValueError):
        return 0
    offset = payload.get("offset") if isinstance(payload, dict) else None
    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        return 0
    return offset


def _advance_rotation(shown: int, total: int) -> None:
    """Move the cursor past the loops this block showed.

    Modulo *total* keeps the file small and the arithmetic honest: the window is a
    ring, and an offset past the end wraps. A block that showed nothing leaves the
    cursor alone — there is nowhere to move to that would show more.
    """
    if shown <= 0 or total <= 0:
        return
    path = paths.state_path(_ROTATION_KEY)
    try:
        makedirs_owner_only(os.path.dirname(path))
        write_text_owner_only(
            path, json.dumps({"offset": (_rotation_offset() + shown) % total})
        )
    except OSError:
        # A cursor that cannot be written costs the next session the same window
        # again; failing the turn over it would cost the turn.
        pass
