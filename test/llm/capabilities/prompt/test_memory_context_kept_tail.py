"""A compaction keeps the claims its kept tail still shows, and nothing older."""

import pytest

from zrb.config.config import CFG
from zrb.llm.capabilities.prompt import memory_context
from zrb.llm.capabilities.prompt.live_context.context import (
    commit_carried_context,
    discard_carried_context,
    render_carried_context,
    render_inherited_context,
)
from zrb.llm.capabilities.tool.memory import remember
from zrb.llm.contracts.memory import paths


@pytest.fixture
def store_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(CFG, "LLM_MEMORY_DIR", str(tmp_path / "memory"), raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_GIT_ENABLED", False, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_ENABLED", True, raising=False)
    paths.ensure_store()
    return tmp_path / "memory"


def _an_older_claim():
    """Put a claim in the list and let a first turn's block write it down."""
    memory_context.note_claims_shown(["older-claim"])
    memory_context.render_memory_block()


def test_a_compaction_keeps_this_turn_and_drops_what_the_summary_replaced(store_dir):
    """The tail survives a compaction, and this turn's recall rides in the tail.

    Clearing the whole list would offer the model a claim it can still read a few
    messages above; keeping the whole list would free nothing, which is the bug
    this branch exists to fix.
    """
    _an_older_claim()
    memory_context.note_claims_shown(["fresh-claim"])
    render_carried_context()
    commit_carried_context()
    shown = memory_context.shown_claim_ids()
    assert "fresh-claim" in shown
    assert "older-claim" not in shown


def _state_files(store_dir) -> dict[str, bytes]:
    """Every per-conversation state file, by name: what a render could change."""
    return {
        path.name: path.read_bytes()
        for path in sorted((store_dir / paths.STATE_DIR).glob("*"))
        if path.is_file()
    }


def test_a_sub_agent_writes_nothing_to_its_parents_state(store_dir):
    """The state is the parent's: handing a sub-agent the block changes none of it.

    Writing there cleared the parent's `fresh`, so a compaction right after a
    delegation freed the claim its kept tail still showed.
    """
    _an_older_claim()
    memory_context.begin_recall_turn()
    memory_context.note_claims_shown(["fresh-claim"])
    before = _state_files(store_dir)
    assert before
    assert render_inherited_context() is not None
    assert _state_files(store_dir) == before
    render_carried_context()
    commit_carried_context()
    assert "fresh-claim" in memory_context.shown_claim_ids()


def test_a_block_the_summary_left_out_shows_none_of_its_claims(store_dir):
    """The cap can drop the block from the summary; then the reader never had it."""
    remember("anchor", "An anchor claim.", pin=True)
    memory_context.render_memory_block()
    memory_context.begin_recall_turn()
    memory_context.note_claims_shown(["fresh-claim"])
    render_carried_context()
    commit_carried_context(block_delivered=False)
    shown = memory_context.shown_claim_ids()
    assert "anchor" not in shown
    assert "fresh-claim" in shown


def test_a_block_the_summary_carried_shows_its_claims(store_dir):
    remember("anchor", "An anchor claim.", pin=True)
    memory_context.render_memory_block()
    memory_context.begin_recall_turn()
    render_carried_context()
    commit_carried_context(block_delivered=True)
    assert "anchor" in memory_context.shown_claim_ids()


def test_a_claim_recalled_turns_before_a_compaction_is_freed_by_it(store_dir):
    """The turns between the first block and a compaction run the delta, not the
    block, so `fresh` has to be emptied by each new prompt or it gathers every
    recall since the conversation began, and the compaction frees none of them."""
    memory_context.render_memory_block()
    memory_context.begin_recall_turn()
    memory_context.note_claims_shown(["early-claim"])
    memory_context.render_memory_delta()
    for _ in range(3):
        memory_context.begin_recall_turn()
        memory_context.render_memory_delta()
    memory_context.begin_recall_turn()
    memory_context.note_claims_shown(["late-claim"])
    render_carried_context()
    commit_carried_context()
    shown = memory_context.shown_claim_ids()
    assert "early-claim" not in shown
    assert "late-claim" in shown


def test_a_compaction_whose_summary_was_refused_frees_nothing(store_dir):
    """The history was kept as it was, so the model can still read every claim."""
    _an_older_claim()
    render_carried_context()
    assert "older-claim" in memory_context.shown_claim_ids()


def test_only_the_last_staged_compaction_is_applied(store_dir):
    """A refused attempt's staged reset is replaced, not run, by the next one."""
    _an_older_claim()
    render_carried_context()
    memory_context.begin_recall_turn()
    memory_context.note_claims_shown(["fresh-claim"])
    render_carried_context()
    commit_carried_context()
    commit_carried_context()
    shown = memory_context.shown_claim_ids()
    assert "fresh-claim" in shown
    assert "older-claim" not in shown


def test_a_discarded_compaction_cannot_be_applied_later(store_dir):
    """A refused summary's staged write is dropped, not kept for a later commit."""
    _an_older_claim()
    render_carried_context()
    discard_carried_context()
    commit_carried_context()
    assert "older-claim" in memory_context.shown_claim_ids()
