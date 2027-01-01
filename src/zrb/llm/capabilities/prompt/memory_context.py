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
import threading
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import TypeGuard

from zrb.config.config import CFG
from zrb.llm.contracts.memory import delta, paths, render, store
from zrb.llm.contracts.memory.model import GLOBAL_SCOPE, Fact, normalize_scope
from zrb.llm.contracts.memory.scope import resolve_active_scope
from zrb.llm.contracts.shared.ambient_state import get_session_ownership_key
from zrb.util.owner_only import makedirs_owner_only, write_text_owner_only

# Serializes state and rotation read-modify-write cycles inside one process;
# atomic temp-file + `os.replace` protects cross-process readers from torn JSON.
_STATE_LOCK = threading.RLock()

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
    core_cap = CFG.LLM_MEMORY_CORE_MAX_CHARS
    today_day = store.today()
    active_scope = normalize_scope(resolve_active_scope(cwd))
    today_entry = store.load_diary(today_day, include_retired=False)
    global_offset = _rotation_offset()
    project_offset = _rotation_offset(active_scope)
    view = render.render_scoped_core_view(
        facts,
        core_cap,
        today_day,
        active_scope=active_scope,
        global_offset=global_offset,
        project_offset=project_offset,
    )
    core = view.text
    v1_layout = paths.is_v1_layout()
    recent = _render_recent(today_day, today_entry, active_scope, v1_layout=v1_layout)
    if record:
        offsets = _session_core_offsets(active_scope, global_offset, project_offset)
        _record_block_baseline(
            facts,
            view.shown_ids,
            today_entry,
            active_scope=active_scope,
            core_offsets=offsets,
        )
        # Advance only on a block this conversation keeps. A copy rendered for a
        # sub-agent or a compaction is not another session's turn, and moving the
        # cursor on it would skip a window nobody read.
        global_counts, project_counts = _tier_loop_counts(view)
        _advance_rotation(global_counts, active_scope, project_counts)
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


def render_memory_delta(*, cwd: str | None = None) -> str | None:
    """Changes and removals since the block went in, or ``None`` when neither."""
    if not is_memory_on():
        return None
    state = _read_state()
    if state is None:
        # No baseline: this turn is a first turn too — a conversation resumed after
        # a restart, or one whose state was never written. It gets the block, which
        # also converts a notes directory the store has not read yet.
        return render_memory_block(cwd=cwd)
    known, shown, diary = state.known, state.shown, state.diary
    # Retired included: this is the path that has to be able to report a forget.
    today_day = store.today()
    today_entry = store.load_diary(today_day, include_retired=True)
    try:
        facts = store.load_facts(include_retired=True, include_bodies=False)
    except OSError:
        return None
    plan = delta.plan_delta(
        facts,
        known,
        shown,
        today_entry,
        diary,
        active_scope=resolve_active_scope(cwd),
        today=today_day,
    )
    if not plan.text:
        # Today's entry may still have advanced; keep the baseline current so it
        # is not re-emitted on the next turn.
        _write_state(
            known,
            shown,
            plan.diary_key,
            core_ids=state.core_ids,
            core_scope=state.core_scope,
            core_offsets=state.core_offsets,
        )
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
        core_ids=state.core_ids,
        core_scope=state.core_scope,
        core_offsets=state.core_offsets,
    )
    return plan.text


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
    global_offset = _rotation_offset()
    project_offset = _rotation_offset(active_scope)
    core_ids = (
        render.render_scoped_core_view(
            facts,
            CFG.LLM_MEMORY_CORE_MAX_CHARS,
            today_day,
            active_scope=active_scope,
            global_offset=global_offset,
            project_offset=project_offset,
        ).shown_ids
        if block_carried
        else ()
    )
    offsets = (
        _session_core_offsets(active_scope, global_offset, project_offset)
        if block_carried
        else None
    )
    _record_block_baseline(
        facts,
        core_ids,
        today_entry,
        keep_shown=False,
        active_scope=active_scope,
        core_offsets=offsets,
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
    state = _read_state()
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
    core_cap = CFG.LLM_MEMORY_CORE_MAX_CHARS
    today = store.today()
    recorded_offsets = state.core_offsets if state is not None else None
    global_offset = (
        recorded_offsets[GLOBAL_SCOPE]
        if recorded_offsets is not None and GLOBAL_SCOPE in recorded_offsets
        else _rotation_offset()
    )
    project_offset = (
        recorded_offsets[active_scope]
        if recorded_offsets is not None and active_scope in recorded_offsets
        else _rotation_offset(active_scope)
    )
    view = render.render_scoped_core_view(
        facts,
        core_cap,
        today,
        active_scope=active_scope,
        global_offset=global_offset,
        project_offset=project_offset,
    )
    return frozenset(view.shown_ids)


def shown_claim_ids() -> frozenset[str]:
    """The claim ids this conversation has already put in front of the model.

    Written by whichever layer showed them — the block, the delta, or a recall —
    so "already shown" is one fact about the conversation rather than one per
    caller. An empty store, or a store whose state was never written, reads as
    nothing shown: the next claim is worth surfacing until something says it was.
    """
    state = _read_state()
    return frozenset(state.shown) if state is not None else frozenset()


def note_claims_shown(claim_ids: "list[str]") -> None:
    """Record claims shown outside the block, so a later turn does not repeat them.

    The same list the block writes, and for the same reason: a claim the model
    has been given is not news. A recalled claim that is retired afterwards then
    earns its "Forget this claim" line, which is right — the model had it.
    """
    with _STATE_LOCK:
        state = _read_state()
        # No state yet is a conversation's first turn, and the hooks run before the
        # block is written: starting from an empty baseline instead of returning keeps
        # the claim out of the next cue, and the block unions it in a moment later.
        known = state.known if state is not None else []
        shown = state.shown if state is not None else []
        diary = state.diary if state is not None else ""
        added = [
            claim_id for claim_id in claim_ids if claim_id and claim_id not in shown
        ]
        if added:
            _write_state(
                known,
                shown + added,
                diary,
                core_ids=state.core_ids if state is not None else None,
                core_scope=state.core_scope if state is not None else None,
                core_offsets=state.core_offsets if state is not None else None,
            )


def unnote_claims_shown(claim_ids: Sequence[str]) -> None:
    """Remove claims from `shown` when a pending delivery was cancelled before reaching the model."""
    drop = {claim_id for claim_id in claim_ids if claim_id}
    if not drop:
        return
    with _STATE_LOCK:
        state = _read_state()
        if state is None:
            return
        remaining = [claim_id for claim_id in state.shown if claim_id not in drop]
        if len(remaining) == len(state.shown):
            return
        _write_state(
            state.known,
            remaining,
            state.diary,
            core_ids=state.core_ids,
            core_scope=state.core_scope,
            core_offsets=state.core_offsets,
        )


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


@dataclass(frozen=True)
class _SessionState:
    known: list[str]
    shown: list[str]
    diary: str
    core_ids: list[str] | None = None
    core_scope: str | None = None
    core_offsets: dict[str, int] | None = None


def _record_block_baseline(
    facts: Sequence[Fact],
    core_ids: Sequence[str],
    today_entry,
    keep_shown: bool = True,
    *,
    active_scope: str | None = None,
    core_offsets: dict[str, int] | None = None,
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
    with _STATE_LOCK:
        delivered = list(core_ids)
        shown = _merge_shown_claim_ids(delivered) if keep_shown else delivered
        _write_state(
            [render.claim_key(fact) for fact in facts],
            shown,
            render.diary_key(today_entry),
            core_ids=delivered,
            core_scope=active_scope,
            core_offsets=core_offsets,
        )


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
    for claim_id in state.shown:
        if claim_id not in shown:
            shown.append(claim_id)
    return shown


def _read_state() -> _SessionState | None:
    try:
        with open(paths.state_path(_get_session_key()), encoding="utf-8") as f:
            payload = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    known = _str_list_or_none(payload.get("known"))
    if known is None:
        return None
    # A state file without `shown` names its known ids only, so every fact the
    # store held counts as shown.
    shown = _str_list_or_none(payload.get("shown"))
    if shown is None:
        shown = [render.id_of(item) for item in known]
    diary = payload.get("diary")
    core_scope = payload.get("core_scope")
    return _SessionState(
        known=known,
        shown=shown,
        diary=diary if isinstance(diary, str) else "",
        core_ids=_str_list_or_none(payload.get("core_ids")),
        core_scope=core_scope if isinstance(core_scope, str) else None,
        core_offsets=_parse_offset_map(payload.get("core_offsets")),
    )


def _str_list_or_none(raw: object) -> list[str] | None:
    if not isinstance(raw, list):
        return None
    return [item for item in raw if isinstance(item, str)]


def _write_state(
    known,
    shown,
    diary_key: str = "",
    *,
    core_ids: Sequence[str] | None = None,
    core_scope: str | None = None,
    core_offsets: dict[str, int] | None = None,
) -> None:
    """Remember which versions the block knew, and which claims it showed.

    Versions, not a timestamp: a fact recorded in the same second as the block is
    neither before nor after by a clock, and a revised claim has to be shown
    again. Deduplicating by slug alone would freeze out every correction.
    """
    payload: dict[str, object] = {
        "known": list(known),
        "shown": list(shown),
        "diary": diary_key,
    }
    if core_ids is not None:
        payload["core_ids"] = list(core_ids)
    if core_scope is not None:
        payload["core_scope"] = core_scope
    if core_offsets is not None:
        payload["core_offsets"] = dict(core_offsets)
    path = paths.state_path(_get_session_key())
    with _STATE_LOCK:
        try:
            _write_json_atomic(path, payload)
        except OSError:
            # Without a record there is no delta, which costs a repeated claim in a
            # later turn. Failing the turn over it would cost the turn.
            pass


def _write_json_atomic(path: str, payload: dict[str, object]) -> None:
    """Write *payload* to *path* atomically via an owner-only sibling temp file."""
    directory = os.path.dirname(path)
    makedirs_owner_only(directory)
    tmp_path = f"{path}.{os.getpid()}.{uuid.uuid4().hex}.tmp"
    try:
        write_text_owner_only(tmp_path, json.dumps(payload))
        os.replace(tmp_path, path)
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _parse_offset_map(raw: object) -> dict[str, int] | None:
    if not isinstance(raw, dict):
        return None
    cleaned = {
        key: value
        for key, value in raw.items()
        if isinstance(key, str) and _is_valid_offset(value)
    }
    return cleaned or None


def _is_valid_offset(value: object) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _session_core_offsets(
    active_scope: str, global_offset: int, project_offset: int
) -> dict[str, int]:
    offsets = {GLOBAL_SCOPE: global_offset}
    if active_scope != GLOBAL_SCOPE:
        offsets[active_scope] = project_offset
    return offsets


def _tier_loop_counts(
    view: render.CoreView,
) -> tuple[tuple[int, int], tuple[int, int]]:
    """Return ``((global_shown, global_total), (project_shown, project_total))``."""
    global_shown = sum(
        1 for fact in view.shown if normalize_scope(fact.scope) == GLOBAL_SCOPE
    )
    global_hidden = sum(
        1 for fact in view.hidden if normalize_scope(fact.scope) == GLOBAL_SCOPE
    )
    project_shown = len(view.shown) - global_shown
    project_hidden = len(view.hidden) - global_hidden
    return (
        (global_shown, global_shown + global_hidden),
        (project_shown, project_shown + project_hidden),
    )


def _get_session_key() -> str:
    """The conversation's key, or this process's when there is no conversation."""
    key = get_session_ownership_key()
    if key == _FALLBACK_KEY:
        return f"{_FALLBACK_KEY}:{_PROCESS_START}"
    return key


def _read_rotation_payload() -> dict[str, object]:
    try:
        with open(paths.state_path(_ROTATION_KEY), encoding="utf-8") as f:
            payload = json.load(f)
    except (OSError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _rotation_offset(scope: str = GLOBAL_SCOPE) -> int:
    """Where *scope*'s loop window starts, or ``0`` when nothing has rotated yet.

    A missing, unreadable or nonsensical cursor reads as zero: the cost of being
    wrong is that this block shows the first window again, and the cost of raising
    would be a turn that cannot start because a scratch file was truncated.
    """
    payload = _read_rotation_payload()
    normalized = normalize_scope(scope)
    if normalized == GLOBAL_SCOPE:
        offset = payload.get("offset")
        return offset if _is_valid_offset(offset) else 0
    scopes = payload.get("scopes")
    if not isinstance(scopes, dict):
        return 0
    offset = scopes.get(normalized)
    return offset if _is_valid_offset(offset) else 0


def _read_rotation_state() -> tuple[int, dict[str, int]]:
    payload = _read_rotation_payload()
    raw_offset = payload.get("offset")
    current_global = raw_offset if _is_valid_offset(raw_offset) else 0
    scopes = _parse_offset_map(payload.get("scopes")) or {}
    return current_global, scopes


def _advance_rotation(
    global_counts: tuple[int, int],
    active_scope: str = GLOBAL_SCOPE,
    project_counts: tuple[int, int] = (0, 0),
) -> None:
    """Move global and active-scope cursors past the loops this block showed.

    Modulo each tier's total keeps the file small and the arithmetic honest: each
    window is its own ring, and an offset past the end wraps. A tier that showed
    nothing leaves its cursor alone.
    """
    g_shown, g_total = global_counts
    p_shown, p_total = project_counts
    normalized = normalize_scope(active_scope)
    advance_global = g_shown > 0 and g_total > 0
    advance_project = normalized != GLOBAL_SCOPE and p_shown > 0 and p_total > 0
    if not advance_global and not advance_project:
        return
    path = paths.state_path(_ROTATION_KEY)
    with _STATE_LOCK:
        current_global, scopes = _read_rotation_state()
        next_global = (
            (current_global + g_shown) % g_total if advance_global else current_global
        )
        if advance_project:
            scopes[normalized] = (scopes.get(normalized, 0) + p_shown) % p_total
        next_payload: dict[str, object] = {"offset": next_global}
        if scopes:
            next_payload["scopes"] = scopes
        try:
            _write_json_atomic(path, next_payload)
        except OSError:
            # A cursor that cannot be written costs the next session the same window
            # again; failing the turn over it would cost the turn.
            pass
