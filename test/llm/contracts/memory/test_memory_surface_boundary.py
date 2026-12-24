"""A reply ends what was pending, and a citation is credited to its own surface."""

import json
import os
from datetime import datetime, timedelta

import pytest

from zrb.config.config import CFG
from zrb.llm.contracts.memory import paths, surface


@pytest.fixture
def store_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(CFG, "LLM_MEMORY_DIR", str(tmp_path / "memory"), raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_GIT_ENABLED", False, raising=False)
    paths.ensure_store()
    return tmp_path / "memory"


def _lines():
    with open(surface.surface_path(), encoding="utf-8") as f:
        return [json.loads(line) for line in f]


def test_a_claim_a_reply_ignored_is_not_cited_by_a_later_one(store_dir):
    """The reply that named nothing is the boundary; a later mention is not a use."""
    surface.record_surfaced(["deploy-api"], surface.SOURCE_RECALL, session="a")
    surface.record_cited("Done, the tests pass.", session="a")
    surface.record_cited("Now about deploy-api, for an unrelated reason.", session="a")
    assert surface.summarize(session="a").cited == 0


def test_a_reply_with_nothing_pending_writes_no_line(store_dir):
    surface.record_surfaced(["deploy-api"], surface.SOURCE_RECALL, session="a")
    surface.record_cited("deploy-api", session="a")
    surface.record_cited("an ordinary reply", session="a")
    surface.record_cited("another one", session="a")
    assert len(_lines()) == 2


def test_another_conversation_citing_the_id_does_not_credit_this_recall(store_dir):
    surface.record_surfaced(["deploy-api"], surface.SOURCE_RECALL, session="a")
    surface.record_surfaced(["deploy-api"], surface.SOURCE_CORE, session="b")
    surface.record_cited("deploy-api", session="b")
    summary = surface.summarize(source=surface.SOURCE_RECALL)
    assert summary.surfaced == 1
    assert summary.cited == 0


def test_a_citation_of_the_block_does_not_credit_an_earlier_recall(store_dir):
    """Same conversation, same id: the citation answered the block, not the cue."""
    surface.record_surfaced(["deploy-api"], surface.SOURCE_RECALL, session="a")
    surface.record_cited("nothing named", session="a")
    surface.record_surfaced(["deploy-api"], surface.SOURCE_CORE, session="a")
    surface.record_cited("deploy-api", session="a")
    assert surface.summarize(source=surface.SOURCE_RECALL).cited == 0
    assert surface.summarize(source=surface.SOURCE_CORE).cited == 1


def test_a_trim_keeps_the_newer_half_and_the_line_that_triggered_it(
    store_dir, monkeypatch
):
    # Four lines' worth: the fifth append finds the cap reached and halves.
    surface.record_surfaced(["claim-0"], surface.SOURCE_RECALL, session="a")
    line_bytes = os.path.getsize(surface.surface_path())
    os.remove(surface.surface_path())
    monkeypatch.setattr(surface, "_MAX_BYTES", line_bytes * 4)
    for index in range(5):
        surface.record_surfaced([f"claim-{index}"], surface.SOURCE_RECALL, session="a")
    assert [line["ids"] for line in _lines()] == [["claim-2"], ["claim-3"], ["claim-4"]]
    assert not os.path.exists(f"{surface.surface_path()}.trim")


def test_a_boundary_written_late_is_replayed_at_its_own_time(store_dir):
    """File order is append order, not turn order; the stamp is the turn order."""
    start = datetime(2026, 12, 24, 10, 0, 0).astimezone()
    surface.record_surfaced(["first"], surface.SOURCE_RECALL, at=start, session="a")
    surface.record_surfaced(
        ["second"], surface.SOURCE_RECALL, at=start + timedelta(minutes=2), session="a"
    )
    surface.record_cited("first", at=start + timedelta(minutes=1), session="a")
    surface.record_cited("second", at=start + timedelta(minutes=3), session="a")
    summary = surface.summarize(today=start.date(), session="a")
    assert summary.surfaced == 2
    assert summary.cited == 2


def test_a_claim_shown_ten_times_and_named_once_is_one_in_ten(store_dir):
    """Counted per showing: the sweep needs "surfaced many times, never cited"."""
    for turn in range(10):
        surface.record_surfaced(["deploy-api"], surface.SOURCE_CORE, session="a")
        reply = "Per deploy-api, port 2222." if turn == 3 else "Done."
        surface.record_cited(reply, session="a")
    summary = surface.summarize(session="a")
    assert (summary.surfaced, summary.cited) == (10, 1)
    assert summary.by_claim == {"deploy-api": (10, 1)}
    assert summary.share == 0.1
