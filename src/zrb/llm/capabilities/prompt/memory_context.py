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
from collections.abc import Callable
from datetime import datetime

from zrb.config.config import CFG
from zrb.llm.contracts.memory import delta, paths, render, store
from zrb.llm.contracts.memory.model import Fact
from zrb.llm.contracts.shared.ambient_state import get_session_ownership_key
from zrb.util.owner_only import makedirs_owner_only, write_text_owner_only

# The process's own start, so two CLI runs in one directory are two sessions.
_PROCESS_START = datetime.now().replace(microsecond=0).isoformat()

# The fallback key `get_session_ownership_key` returns outside a chat run.
_FALLBACK_KEY = "default"


def is_memory_on() -> bool:
    return bool(CFG.LLM_MEMORY_ENABLED)


# What a render of the block does to the state a later delta diffs against.
# A first turn writes it at once: the block is in front of the reader. A
# compaction stages it, because the summary the block rides in can still be
# refused, and resetting `shown` for a compaction that did not happen would offer
# the model claims it can still read. A sub-agent writes nothing: it inherited
# the block, and the state belongs to the parent, whose messages are all intact.
BLOCK_FIRST_TURN = "first-turn"
BLOCK_COMPACTION = "compaction"
BLOCK_INHERITED = "inherited"

# A compaction's staged write, per conversation. It takes whether the block
# reached the summary: a cap that left the block out did not show its claims.
_staged_commits: dict[str, Callable[[bool], None]] = {}
_staged_lock = threading.Lock()


def commit_lost_context_block(block_delivered: bool = True) -> None:
    """Write down the compaction block this conversation last rendered, if any.

    Called once the summary has replaced the history; a refused summary never
    calls it, and its staged write is replaced by the next compaction's.
    *block_delivered* is false when the cap left the block out of the summary:
    `shown` is still reset, since the older messages are gone, but the block's
    own claims are not counted as shown.
    """
    with _staged_lock:
        commit = _staged_commits.pop(_get_session_key(), None)
    if commit is not None:
        commit(block_delivered)


def discard_lost_context_block() -> None:
    """Drop this conversation's staged compaction write, if one is left.

    A compaction that did not replace the history never commits, and its staged
    write holds the facts it rendered from: left in place, it is kept for the
    life of the process.
    """
    with _staged_lock:
        _staged_commits.pop(_get_session_key(), None)


def render_memory_block(mode: str = BLOCK_FIRST_TURN) -> str | None:
    """The injected block, or ``None`` when there is nothing to remember yet.

    *mode* says what the render writes; see `BLOCK_FIRST_TURN` and its siblings.
    A compaction's messages that carried the last block are gone, so the claims
    they showed are gone with them and a cue may offer one again. The state keeps
    two lists for that reason: `shown` is what the reader still holds and resets
    at a compaction, `ever_shown` is what it was ever given and does not — a
    claim retired after the compaction still has to be said out loud, because
    the session was answering from it.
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
    # The block may only show a day the store still remembers. `forget` keeps the
    # file, so a plain read here would print the day the tools had just retired —
    # the block undoing the forget on the next render.
    today_entry = store.load_diary(today_day, include_retired=False)
    core = render.cut_lines(render.render_core(facts, today_day), core_cap)
    recent = _render_recent(today_day, today_entry)

    def commit(block_delivered: bool = True) -> None:
        _record_block_baseline(
            facts,
            core if block_delivered else "",
            today_day,
            today_entry,
            for_lost_context=mode == BLOCK_COMPACTION,
        )

    if mode == BLOCK_FIRST_TURN:
        commit()
    elif mode == BLOCK_COMPACTION:
        with _staged_lock:
            _staged_commits[_get_session_key()] = commit
    if not core.strip() and not recent.strip():
        return None
    # The block carries its own address and budget: it tells the model to read
    # `facts/<id>.md`, and a relative path with no root is one it cannot open.
    return render.compose_memory(
        core, recent, store_root, render.core_budget(facts, core_cap, today_day)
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
    known, shown, ever_shown, diary, _fresh = state
    plan = _plan_delta(known, ever_shown, diary)
    if plan is None:
        return None
    if not plan.text:
        # Today's entry may still have advanced; keep the baseline current so it
        # is not re-emitted on the next turn.
        _write_state(known, shown, plan.diary_key, ever_shown)
        return None
    _advance_baseline(known, shown, ever_shown, plan)
    return plan.text


def _plan_delta(known, ever_shown, diary):
    """The turn's delta, or ``None`` when the store cannot be read."""
    # Retired included: this is the path that has to be able to report a forget.
    today_entry = store.load_diary(store.today(), include_retired=True)
    try:
        facts = store.load_facts(include_retired=True)
    except OSError:
        return None
    # `ever_shown`, not `shown`: a compaction resets what the reader holds, and a
    # claim retired in the same breath still has to earn its tombstone. The wider
    # list also keeps a re-delivered core line out of the delta.
    return delta.plan_delta(facts, known, ever_shown, today_entry, diary)


def _advance_baseline(known, shown, ever_shown, plan) -> None:
    """Move the baseline on by what this delta said, and no further.

    A fact left out by the three-line cap stays unseen and appears on the next
    turn, which is why the emitted ids rather than the planned ones are recorded.
    """
    emitted_ids = [render.id_of(key) for key in plan.emitted]
    kept = [
        key
        for key in known
        if render.id_of(key) not in set(plan.forgotten) | set(emitted_ids)
    ]
    _write_state(
        kept + list(plan.emitted),
        _extended(shown, plan.forgotten, emitted_ids),
        plan.diary_key,
        _extended(ever_shown, plan.forgotten, emitted_ids),
    )


def _extended(claim_ids, forgotten, emitted_ids) -> list[str]:
    """Drop the forgotten ids, then add the ones just emitted, once each."""
    kept = [claim_id for claim_id in claim_ids if claim_id not in set(forgotten)]
    return kept + [item for item in emitted_ids if item not in kept]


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
    core = render.cut_lines(render.render_core(facts, today), core_cap)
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


def begin_recall_turn() -> None:
    """Empty `fresh`: a new prompt has arrived, and the last one's recall is old.

    `fresh` is what a compaction keeps as still in front of the reader, because
    this turn's recall rides in the tail the compaction keeps. Only the block
    consumes it, and the block runs on the first turn and at a compaction, not on
    the turns between; left alone, `fresh` would gather every claim recalled since
    the conversation began and the compaction would keep all of them buried.
    Called on every prompt, recalled or not, so it never holds more than one turn.
    """
    state = _read_state()
    if state is None or not state[4]:
        return
    known, shown, ever_shown, diary, _fresh = state
    _write_state(known, shown, diary, ever_shown, fresh=[])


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
    known, shown, ever_shown, diary, fresh = (
        state if state is not None else ([], [], [], "", [])
    )
    added = [claim_id for claim_id in claim_ids if claim_id and claim_id not in shown]
    if added:
        still_ever = ever_shown + [
            claim_id for claim_id in added if claim_id not in ever_shown
        ]
        _write_state(
            known,
            shown + added,
            diary,
            still_ever,
            fresh=fresh + [claim_id for claim_id in added if claim_id not in fresh],
        )


def _render_recent(today_day: str, today_entry) -> str:
    return render.cut_lines(
        render.render_recent(
            store.latest_handover(today_day),
            today_entry,
            store.recent_log_lines(CFG.LLM_MEMORY_RECENT_LOG_LINES),
            previous_entry=store.latest_diary_before(today_day),
            week_note=store.latest_week_note(today_day),
        ),
        CFG.LLM_MEMORY_RECENT_MAX_CHARS,
    )


def _record_block_baseline(
    facts: "list[Fact]",
    core: str,
    today_day: str,
    today_entry,
    for_lost_context: bool,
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

    *for_lost_context* drops `shown` back to what this block itself carries: a
    compaction replaced the messages that held the earlier claims, so a cue may
    offer one again. `ever_shown` keeps them across the reset, so a claim retired
    afterwards is still announced rather than dropped in silence.

    The diary key is the version the block could show, so a day already retired
    leaves none. The delta's `Forget the day` is for a day the model was told
    about; recording a retired one here would announce a forget of a line the
    block had just printed, which contradicts the block beside it.

    A compaction whose summary had no room for the block passes an empty *core*:
    no claim of it reached the reader, so none is counted as shown.
    """
    rendered = set(core.splitlines())
    core_ids = _get_core_claim_ids(facts, rendered, today_day)
    state = _read_state()
    if for_lost_context:
        # A compaction replaced the older messages but kept the tail, and this
        # turn's recall rides in the message it keeps: those claims are still in
        # front of the reader, so they stay shown. Everything the block showed
        # earlier went with the messages the summary replaced.
        fresh = state[4] if state is not None else []
        shown = list(dict.fromkeys([*core_ids, *fresh]))
    else:
        shown = _merge_shown_claim_ids(core_ids)
    ever_shown = list(core_ids)
    if state is not None:
        for claim_id in (*state[1], *state[2]):
            if claim_id not in ever_shown:
                ever_shown.append(claim_id)
    _write_state(
        [render.claim_key(fact) for fact in facts],
        shown,
        render.diary_key(today_entry),
        ever_shown,
        fresh=[],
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
    because the tombstone is decided from this list. A compaction re-renders the
    block through this same function.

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


def _load_state() -> dict | None:
    """The state file as a dict, or ``None`` when it is absent or unreadable."""
    try:
        with open(paths.state_path(_get_session_key()), encoding="utf-8") as f:
            payload = json.load(f)
    except (OSError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def _string_list(payload: dict, key: str, fallback: list[str]) -> list[str]:
    """A list of ids from *payload*, or *fallback* when the key is not a list.

    An empty list is a value, not a miss: a compaction writes `shown: []` and that
    is precisely what it means, so only a missing or wrong-typed key falls back.
    """
    value = payload.get(key)
    if not isinstance(value, list):
        return fallback
    return [item for item in value if isinstance(item, str)]


def _read_state() -> tuple[list[str], list[str], list[str], str, list[str]] | None:
    """The state: known versions, shown, ever shown, the diary key, then fresh.

    `shown` is what the reader still holds, and a compaction resets it because
    the messages carrying those claims went with it. `ever_shown` survives the
    reset: a claim retired after the compaction still has to be announced, since
    the session was answering from it. A state file written before the split has
    `shown` only, and there the two lists are the same.

    `fresh` is what another layer put in front of the model since the block last
    ran. A compaction replaces the older messages but keeps the tail, and this
    turn's recall rides in the message it keeps, so those claims are still in
    front of the reader even though `shown` is about to be cleared.
    """
    payload = _load_state()
    if payload is None:
        return None
    known = payload.get("known")
    if not isinstance(known, list):
        return None
    known_ids = [item for item in known if isinstance(item, str)]
    # A state file without `shown` names its known ids only, so every fact the
    # store held counts as shown.
    known_as_shown = [render.id_of(item) for item in known_ids]
    shown = _string_list(payload, "shown", known_as_shown)
    ever_shown = _string_list(payload, "ever_shown", shown)
    diary = payload.get("diary")
    return (
        known_ids,
        shown,
        ever_shown,
        diary if isinstance(diary, str) else "",
        _string_list(payload, "fresh", []),
    )


def _write_state(
    known,
    shown,
    diary_key: str = "",
    ever_shown: list[str] | None = None,
    fresh: list[str] | None = None,
) -> None:
    """Remember which versions the block knew, and which claims it showed.

    Versions, not a timestamp: a fact recorded in the same second as the block is
    neither before nor after by a clock, and a revised claim has to be shown
    again. Deduplicating by slug alone would freeze out every correction.

    `fresh` is carried over unless the caller names a value: it belongs to the
    layers that run before the block, and only the block consumes it.
    """
    if fresh is None:
        previous = _read_state()
        fresh = previous[4] if previous is not None else []
    path = paths.state_path(_get_session_key())
    try:
        makedirs_owner_only(os.path.dirname(path))
        write_text_owner_only(
            path,
            json.dumps(
                {
                    "known": list(known),
                    "shown": list(shown),
                    "ever_shown": list(shown if ever_shown is None else ever_shown),
                    "diary": diary_key,
                    "fresh": list(fresh),
                }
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
