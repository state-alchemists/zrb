"""The surfaced and cited ledger: what a window showed, and what came back."""

from datetime import date, datetime

import pytest

from zrb.config.config import CFG
from zrb.llm.contracts.memory import paths, surface


@pytest.fixture
def store_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(CFG, "LLM_MEMORY_DIR", str(tmp_path / "memory"), raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_GIT_ENABLED", False, raising=False)
    paths.ensure_store()
    return tmp_path / "memory"


def test_a_surfaced_claim_counts_until_a_reply_names_it(store_dir):
    """Surfaced and cited are different numbers, and the gap is the finding.

    A claim shown fifty times and named never is a claim to rewrite or retire;
    without the two counts apart there is no way to tell it from a good one.
    """
    surface.record_surfaced(["deploy-api", "staging-ssh-port"], surface.SOURCE_RECALL)
    summary = surface.summarize()
    assert summary.surfaced == 2
    assert summary.cited == 0
    assert summary.share == 0.0
    surface.record_cited("The staging-ssh-port claim still holds.")
    summary = surface.summarize()
    assert summary.cited == 1
    assert summary.share == 0.5


def test_an_id_inside_a_longer_id_is_not_a_citation(store_dir):
    """`umg-config` is not `umg-config-freeze`; a substring is not evidence."""
    surface.record_surfaced(["umg-config"], surface.SOURCE_RECALL)
    surface.record_cited("I looked at umg-config-freeze instead.")
    assert surface.summarize().cited == 0


def test_a_claim_never_surfaced_cannot_be_cited(store_dir):
    """A reply that happens to name a stored id proves nothing about the store."""
    surface.record_cited("The deploy-api claim was right.")
    summary = surface.summarize()
    assert summary.surfaced == 0
    assert summary.cited == 0


def test_a_citation_is_counted_once_however_often_it_is_named(store_dir):
    surface.record_surfaced(["deploy-api"], surface.SOURCE_RECALL)
    surface.record_cited("deploy-api, and again deploy-api.")
    surface.record_cited("deploy-api one more time.")
    assert surface.summarize().cited == 1


def test_the_summary_splits_by_the_layer_that_showed_it(store_dir):
    """A block line and a cue line are not the same evidence of anything."""
    surface.record_surfaced(["a-one"], surface.SOURCE_RECALL)
    surface.record_surfaced(["a-two"], surface.SOURCE_CORE)
    assert surface.summarize().by_source == {
        surface.SOURCE_RECALL: 1,
        surface.SOURCE_CORE: 1,
    }


def test_a_half_written_line_is_skipped_rather_than_repaired(store_dir):
    """The ledger is appended from a hook thread; a torn line must not stop it."""
    surface.record_surfaced(["deploy-api"], surface.SOURCE_RECALL)
    with open(surface.surface_path(), "a", encoding="utf-8") as f:
        f.write('{"at": "2026-12-24T10:00:00", "ids": ["tor')
    assert surface.summarize().surfaced == 1


def test_the_window_drops_what_is_older_than_it(store_dir):
    surface.record_surfaced(
        ["deploy-api"], surface.SOURCE_RECALL, at=datetime(2026, 1, 1, 9, 0)
    )
    assert surface.summarize(days=30, today=date(2026, 6, 1)).surfaced == 0
    assert surface.summarize(days=365, today=date(2026, 6, 1)).surfaced == 1
