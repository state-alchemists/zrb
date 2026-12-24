"""A compaction keeps the claims its kept tail still shows, and nothing older."""

import pytest

from zrb.config.config import CFG
from zrb.llm.capabilities.prompt import memory_context
from zrb.llm.capabilities.prompt.live_context.context import (
    commit_carried_context,
    render_carried_context,
    render_inherited_context,
)
from zrb.llm.contracts.memory import paths


@pytest.fixture
def store_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(CFG, "LLM_MEMORY_DIR", str(tmp_path / "memory"), raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_GIT_ENABLED", False, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_ENABLED", True, raising=False)
    paths.ensure_store()
    return tmp_path / "memory"


def _an_older_claim():
    """Put a claim in the list and let a normal block write it down as shown."""
    memory_context.note_claims_shown(["older-claim"])
    render_inherited_context()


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


def test_a_sub_agent_keeps_what_its_parent_still_holds(store_dir):
    """A sub-agent was given the block; it took nothing away from its parent."""
    _an_older_claim()
    render_inherited_context()
    assert "older-claim" in memory_context.shown_claim_ids()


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
