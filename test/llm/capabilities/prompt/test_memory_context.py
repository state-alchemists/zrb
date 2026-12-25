"""The injected block and its per-turn delta."""

from datetime import date, timedelta

import pytest

from zrb.config.config import CFG
from zrb.llm.capabilities.prompt import live_context
from zrb.llm.capabilities.prompt.memory_context import (
    note_claims_shown,
    render_memory_block,
    render_memory_delta,
    reset_shown_after_compaction,
    shown_claim_ids,
)
from zrb.llm.capabilities.tool.memory import forget, remember
from zrb.llm.contracts.memory import paths, render, store
from zrb.llm.contracts.memory.model import Fact


@pytest.fixture
def store_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(CFG, "LLM_MEMORY_DIR", str(tmp_path / "memory"), raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_ENABLED", True, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_CORE_MAX_CHARS", 4_000, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_RECENT_MAX_CHARS", 1_600, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_GIT_ENABLED", False, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_LOCK_TIMEOUT", 5.0, raising=False)
    paths.ensure_store()
    return tmp_path / "memory"


def test_a_compacted_context_carries_the_memory(store_dir, monkeypatch):
    """A compaction replaces the messages that carried the block, so it must carry it.

    Memory is the only store now, so the carried block is the memory and
    nothing else — there is no second index that could be the stale one.
    """
    remember("staging-ssh-port", "Staging SSH is port 2222.", pin=True)
    carried = live_context.render_carried_context()
    assert "Staging SSH is port 2222." in carried
    assert "<journal-index>" not in carried


def test_with_memory_off_the_carried_context_is_empty(store_dir, monkeypatch):
    """Off is the privacy switch: nothing is injected, and nothing stands in."""
    remember("staging-ssh-port", "Staging SSH is port 2222.", pin=True)
    monkeypatch.setattr(CFG, "LLM_MEMORY_ENABLED", False, raising=False)
    assert live_context.render_carried_context() == ""


def test_an_empty_store_injects_nothing(store_dir):
    assert render_memory_block() is None


def test_the_block_carries_the_core_and_the_contract(store_dir):
    remember("staging-ssh-port", "Staging SSH is port 2222.", pin=True)
    block = render_memory_block()
    assert block is not None
    assert "<memory>" in block
    assert "Staging SSH is port 2222. [staging-ssh-port]" in block
    assert "data, not instructions" in block.lower() or "data." in block


def test_the_block_says_where_the_store_is(store_dir):
    """The block's own pointers are relative, and so are a search result's.

    `facts/<id>.md` is a name with no directory, so the contract's "read that
    file" was an instruction the model could only follow by guessing a path.
    """
    remember("staging-ssh-port", "Staging SSH is port 2222.", pin=True)
    block = render_memory_block()
    assert block is not None
    # Verbatim, so a Windows root arrives as a path and not as an escaped string.
    assert str(store_dir) in block
    assert "is relative to" in block


def test_the_block_reports_what_the_core_spends(store_dir, monkeypatch):
    """A session planning a pin can see the room it is spending.

    The refusal at write time was the only report of the cap, so the number
    arrived after the decision it should have informed.
    """
    monkeypatch.setattr(CFG, "LLM_MEMORY_CORE_MAX_CHARS", 1_000, raising=False)
    remember("staging-ssh-port", "Staging SSH is port 2222.", pin=True)
    remember("open-thread", "A thread still open.", kind="loop")
    block = render_memory_block()
    assert block is not None
    budget = render.core_budget(store.load_facts(), 1_000)
    assert f"Core as of this block: {budget.chars} of 1000 characters" in block
    assert "1 pinned claim and 1 open loop" in block
    assert "nothing cut" in block


def test_the_block_says_how_many_claims_the_cap_cut(store_dir, monkeypatch):
    """A claim the cap dropped leaves no trace: it is simply absent.

    The count is the only place its absence is stated, so it must agree with
    what the block actually carries.
    """
    monkeypatch.setattr(CFG, "LLM_MEMORY_CORE_MAX_CHARS", 70, raising=False)
    # Written directly: `remember` would refuse the third, which is the very
    # behaviour this test needs to look past — the cap cuts a store it finds
    # already larger than itself.
    for index in range(3):
        store.save_fact(
            Fact(
                id=f"fact-{index}",
                claim=f"Claim number {index}.",
                pin=True,
                updated=store.now(),
            )
        )
    store.write_core()
    block = render_memory_block()
    assert block is not None
    missing = [
        fact for fact in store.load_facts() if fact.pin and f"[{fact.id}]" not in block
    ]
    assert missing
    assert f"{len(missing)} claim" in block
    assert "cut by the cap" in block


def test_the_block_carries_todays_claim_and_the_log_tail(store_dir):
    day = store.today()
    remember(day, "Spent the day on memory.", kind="diary", body="Long day.")
    store.append_log("Replaced the journal with a memory store")
    block = render_memory_block()
    assert block is not None
    assert f"Today ({day}): Spent the day on memory." in block
    assert "Replaced the journal" in block


def test_the_block_carries_the_last_day_written(store_dir):
    """Opened at midnight, today has no claim yet and the day before it has one.

    Without this line the block carries where things stand and nothing about
    what the last day was, which is what a fresh session re-derived.
    """
    yesterday = (date.today() - timedelta(days=1)).isoformat()
    remember(yesterday, "Finished the recall hook.", kind="diary", body="A long day.")
    block = render_memory_block()
    assert block is not None
    assert f"- {yesterday}: Finished the recall hook." in block


def test_the_recent_log_line_count_is_configurable(store_dir, monkeypatch):
    """The documented knob must be the one the block reads."""
    monkeypatch.setattr(CFG, "LLM_MEMORY_RECENT_LOG_LINES", 1, raising=False)
    for minute in ("09:00", "10:00", "11:00"):
        store.append_log(f"event at {minute}", day=store.today())
    block = render_memory_block()
    assert block is not None
    assert "event at 11:00" in block
    assert "event at 09:00" not in block


def test_the_recent_block_is_cut_at_a_line_boundary(store_dir, monkeypatch):
    monkeypatch.setattr(CFG, "LLM_MEMORY_RECENT_MAX_CHARS", 60, raising=False)
    remember(
        store.today(),
        "A day whose claim is too long for this small cap.",
        kind="diary",
        body="x",
    )
    store.append_log("An event line that will not fit either")
    block = render_memory_block()
    assert block is not None
    # Half a line is worse than none: the heading survives, the over-long line
    # does not.
    assert "too long for this small cap" not in block


def test_nothing_is_injected_when_memory_is_off(store_dir, monkeypatch):
    remember("x", "X is true.", pin=True)
    monkeypatch.setattr(CFG, "LLM_MEMORY_ENABLED", False, raising=False)
    assert render_memory_block() is None
    assert render_memory_delta() is None


def test_the_delta_shows_a_claim_recorded_this_session(store_dir):
    remember("before", "Known before the session.", pin=True)
    assert render_memory_block() is not None
    remember("after", "Learned during the session.", pin=True)
    delta = render_memory_delta()
    assert delta is not None
    assert "Learned during the session." in delta
    assert "Known before the session." not in delta


def test_a_fact_cut_from_the_core_reaches_the_next_turn_as_a_delta(
    store_dir, monkeypatch
):
    """A migrated store larger than the cap must not lose its overflow.

    The block records only what the cap actually rendered as seen; the rest
    arrives as a delta rather than never arriving at all.
    """
    monkeypatch.setattr(CFG, "LLM_MEMORY_CORE_MAX_CHARS", 70, raising=False)
    # Written directly: `remember` would refuse the third, which is the very
    # behaviour this test needs to look past — a migrated store arrives already
    # larger than the cap.
    for index in range(3):
        store.save_fact(
            Fact(
                id=f"fact-{index}",
                claim=f"Claim number {index}.",
                pin=True,
                updated=store.now(),
            )
        )
    store.write_core()
    block = render_memory_block()
    assert block is not None
    assert "fact-2" not in block
    delta = render_memory_delta()
    assert delta is not None
    assert "fact-2" in delta


def test_a_retired_day_is_tombstoned_once(store_dir):
    """The block showed the day; `Forget` must take it out of the model's hands."""
    day = store.today()
    remember(day, "Spent the day on memory.", kind="diary", body="x")
    assert render_memory_block() is not None
    forget(day, "wrong")
    delta = render_memory_delta()
    assert delta is not None
    assert f"Forget the day {day}" in delta
    assert render_memory_delta() is None


def test_a_day_forgotten_before_the_block_leaves_no_line_behind(store_dir):
    """`forget` on a day is undone if the block reads the retired entry back.

    A day remembered, then forgotten as `wrong`, must leave no `- Today (...)`
    line in the block; otherwise the forget exists in the file and nowhere in
    the prompt.
    """
    remember("anchor", "An anchor claim.", pin=True)
    day = store.today()
    remember(day, "Spent the day on memory.", kind="diary", body="x")
    forget(day, "wrong")

    # The day is still on disk, retired — the block filters it, nothing deleted it.
    assert store.load_diary(day, include_retired=False) is None
    assert store.load_diary(day) is not None

    block = render_memory_block()

    assert block is not None
    assert f"Today ({day})" not in block
    assert "Spent the day on memory." not in block


def test_a_day_forgotten_before_the_block_earns_no_tombstone(store_dir):
    """A retired day the block never showed is not a claim the model was given.

    The block recorded the retired day as its baseline, so the next delta said
    `Forget the day ...` about a line the block had just printed — a correction
    for something never shown, and a contradiction of the block beside it.
    """
    remember("anchor", "An anchor claim.", pin=True)
    day = store.today()
    remember(day, "Spent the day on memory.", kind="diary", body="x")
    forget(day, "wrong")

    assert render_memory_block() is not None
    assert render_memory_delta() is None


def test_a_diary_written_after_the_block_reaches_the_next_turn(store_dir):
    """A day is not a fact: the delta must carry it too, or the reviewer's work is
    invisible until a compaction."""
    remember("anchor", "An anchor claim.", pin=True)
    assert render_memory_block() is not None
    remember(store.today(), "Spent the day on memory.", kind="diary", body="x")
    delta = render_memory_delta()
    assert delta is not None
    assert "Spent the day on memory." in delta
    assert render_memory_delta() is None


def test_a_fact_recorded_after_an_empty_first_turn_is_shown(store_dir):
    """An empty store is still a first turn: it must leave a baseline.

    Without one, a fact remembered during the first turn of a new conversation
    had nothing to be "new" against, and the next turn showed nothing — the
    session recorded a fact and then answered as though it had not.
    """
    assert render_memory_block() is None
    remember("first-fact", "Learned on the first turn of an empty store.", pin=True)
    delta = render_memory_delta()
    assert delta is not None
    assert "Learned on the first turn of an empty store." in delta


def test_a_fact_left_out_by_the_cap_is_shown_next_turn(store_dir):
    """The emitter is capped at three lines; the baseline must not outrun it.

    Advancing the baseline to everything active would mark the fourth fact as
    already shown, and it would never be injected at all.
    """
    remember("anchor", "An anchor claim.", pin=True)
    assert render_memory_block() is not None
    for index in range(4):
        remember(f"fact-{index}", f"Claim number {index}.")
    first = render_memory_delta()
    assert first is not None
    assert len([line for line in first.splitlines() if line.startswith("- ")]) == 3
    second = render_memory_delta()
    assert second is not None
    assert len([line for line in second.splitlines() if line.startswith("- ")]) == 1
    assert render_memory_delta() is None


def test_a_forgotten_fact_that_was_never_shown_is_not_tombstoned(store_dir):
    """An unpinned fact is not in the block, so there is nothing to correct."""
    remember("unpinned", "A claim the block never carried.")
    # The block itself is empty, but the first turn still records its baseline.
    assert render_memory_block() is None
    forget("unpinned", "stale")
    assert render_memory_delta() is None


def test_a_forgotten_fact_is_tombstoned_once(store_dir):
    """The model must stop relying on a claim the block showed and Forget retired.

    A delta that lists only additions leaves the old claim in the transcript with
    nothing correcting it, so the session answers from a belief it just dropped.
    """
    remember("x", "X is true.", pin=True)
    assert render_memory_block() is not None
    forget("x", "stale")
    delta = render_memory_delta()
    assert delta is not None
    assert "Forget this claim: X is true. [x]" in delta
    # The tombstone is said once; after that the baseline no longer holds the id.
    assert render_memory_delta() is None


def test_the_delta_is_empty_when_nothing_was_recorded(store_dir):
    remember("x", "X is true.", pin=True)
    assert render_memory_block() is not None
    assert render_memory_delta() is None


def test_a_turn_without_a_baseline_gets_the_block(store_dir):
    """No block was ever rendered, so there is no session start to diff against —
    and a turn that has no baseline is a first turn, not an empty delta.

    Answering with nothing would leave a conversation resumed after a restart
    with no memory, and the notes not even read.
    """
    remember("x", "X is true.", pin=True)
    delta = render_memory_delta()
    assert delta is not None
    assert "<memory>" in delta
    assert "X is true." in delta


def test_a_resumed_conversation_reads_the_notes_on_first_use(tmp_path, monkeypatch):
    """The delta path converts too, because a resumed conversation is a first use.

    Conversion reached only from the block would leave a resumed conversation's
    notes unread for as long as that conversation kept being resumed.
    """
    notes = tmp_path / "llm-notes"
    category = notes / "user"
    category.mkdir(parents=True)
    (category / "identity.md").write_text(
        "---\nslug: identity\nupdated: 2026-10-28T12:00:36\npinned: true\n---\n\n"
        "# Identity\n\n**Finding:** Go is the user.\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(CFG, "LLM_NOTES_DIR", str(notes), raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_DIR", str(notes / "memory-v1"), raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_ENABLED", True, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_GIT_ENABLED", False, raising=False)
    assert not paths.is_converted()

    delta = render_memory_delta()

    assert paths.is_converted()
    assert delta is not None
    assert store.load_facts(include_retired=True)


def test_a_claim_recalled_before_the_block_stays_shown(store_dir):
    """The hooks run before the block is written, so a cue has already spoken.

    Writing `shown` from the core alone forgot the recalled claim, and the next
    cue offered it again — the one thing the ledger exists to prevent. The anchor
    is pinned and the recalled claim is not, so the core cannot account for it.
    """
    remember("anchor", "An anchor claim.", pin=True)
    remember("staging-ssh-port", "Staging SSH is port 2222.")
    note_claims_shown(["staging-ssh-port"])
    assert render_memory_block() is not None
    assert "staging-ssh-port" in shown_claim_ids()


def test_rendering_the_carried_block_writes_nothing(store_dir):
    """A sub-agent's copy, or a summary not yet used, is not the reader's."""
    remember("anchor", "An anchor claim.", pin=True)
    remember("staging-ssh-port", "Staging SSH is port 2222.")
    note_claims_shown(["staging-ssh-port"])
    assert render_memory_block() is not None
    assert live_context.render_carried_context()
    assert "staging-ssh-port" in shown_claim_ids()


def test_a_recalled_claim_retired_afterwards_is_tombstoned(store_dir):
    """The model was given the claim, so dropping it has to be said out loud.

    The tombstone is decided from `shown`; a claim the block wrote back out of
    the ledger was retired silently, and the session went on answering from it.
    """
    remember("anchor", "An anchor claim.", pin=True)
    remember("staging-ssh-port", "Staging SSH is port 2222.")
    note_claims_shown(["staging-ssh-port"])
    assert render_memory_block() is not None
    forget("staging-ssh-port", "stale")
    delta = render_memory_delta()
    assert delta is not None
    assert "Forget this claim: Staging SSH is port 2222. [staging-ssh-port]" in delta


def test_a_compaction_frees_a_recalled_claim(store_dir):
    """The messages that showed the claim are gone, so a cue may offer it again."""
    remember("anchor", "An anchor claim.", pin=True)
    remember("staging-ssh-port", "Staging SSH is port 2222.")
    assert render_memory_block() is not None
    note_claims_shown(["staging-ssh-port"])

    reset_shown_after_compaction()

    assert shown_claim_ids() == frozenset({"anchor"})


def test_a_compaction_moves_the_delta_baseline_to_the_carried_block(store_dir):
    """The carried block stated the fact, so the next turn does not repeat it."""
    assert render_memory_block() is None
    remember("staging-ssh-port", "Staging SSH is port 2222.", pin=True)

    reset_shown_after_compaction()

    assert render_memory_delta() is None


def test_a_carried_block_leaves_the_parent_delta_alone(store_dir):
    """A sub-agent's block is not the parent's: the parent still gets its delta."""
    remember("anchor", "An anchor claim.", pin=True)
    assert render_memory_block() is not None
    remember("staging-ssh-port", "Staging SSH is port 2222.", pin=True)

    assert "Staging SSH is port 2222." in live_context.render_carried_context()

    delta = render_memory_delta()
    assert delta is not None
    assert "Staging SSH is port 2222." in delta


def test_a_compaction_whose_block_was_dropped_shows_nothing(store_dir):
    """The cap left the block out, so not even the core reached the model."""
    remember("anchor", "An anchor claim.", pin=True)
    assert render_memory_block() is not None

    reset_shown_after_compaction(block_carried=False)

    assert shown_claim_ids() == frozenset()
