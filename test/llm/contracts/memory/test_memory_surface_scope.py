"""A citation belongs to the conversation that was shown the claim."""

import json

import pytest

from zrb.config.config import CFG
from zrb.llm.contracts.memory import paths, surface


@pytest.fixture
def store_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(CFG, "LLM_MEMORY_DIR", str(tmp_path / "memory"), raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_GIT_ENABLED", False, raising=False)
    paths.ensure_store()
    return tmp_path / "memory"


def _citation_lines():
    """Every line that records a citation, read the way `/usage` reads it."""
    with open(surface.surface_path(), encoding="utf-8") as f:
        return [json.loads(line) for line in f if '"cited"' in line]


def test_a_claim_shown_to_one_conversation_is_not_cited_by_another(store_dir):
    """A word that happens to be an id proves nothing about another session.

    Without this, an ordinary reply in one conversation marks a claim that a
    different conversation was shown a fortnight ago, and the ratio stops
    meaning what `/usage` says it means.
    """
    surface.record_surfaced(["deploy-api"], surface.SOURCE_RECALL, session="a")
    surface.record_cited("the deploy-api claim holds", session="b")
    assert surface.summarize(session="a").cited == 0


def test_a_claim_cited_once_is_counted_once(store_dir):
    surface.record_surfaced(["deploy-api"], surface.SOURCE_RECALL, session="a")
    surface.record_cited("deploy-api, and again deploy-api", session="a")
    surface.record_cited("deploy-api one more time", session="a")
    assert surface.summarize(session="a").cited == 1


def test_a_claim_shown_again_can_be_cited_again(store_dir):
    """The pair is per showing: a reply cites only what arrived since the last one."""
    surface.record_surfaced(["deploy-api"], surface.SOURCE_RECALL, session="a")
    surface.record_cited("deploy-api", session="a")
    surface.record_surfaced(["deploy-api"], surface.SOURCE_RECALL, session="a")
    surface.record_cited("deploy-api", session="a")
    assert len(_citation_lines()) == 2


def test_the_summary_counts_the_cue_alone_when_asked(store_dir):
    surface.record_surfaced(["pinned-claim"], surface.SOURCE_CORE, session="a")
    surface.record_surfaced(["cue-claim"], surface.SOURCE_RECALL, session="a")
    summary = surface.summarize(source=surface.SOURCE_RECALL, session="a")
    assert summary.surfaced == 1
    assert summary.by_source == {surface.SOURCE_RECALL: 1}


def test_a_torn_line_does_not_swallow_the_line_after_it(store_dir):
    """A crash between the bytes and the newline must cost one line, not two."""
    surface.record_surfaced(["first-claim"], surface.SOURCE_RECALL, session="a")
    with open(surface.surface_path(), "a", encoding="utf-8") as f:
        f.write('{"at": "2026-12-24T10:00:00", "ids": ["tor')
    surface.record_surfaced(["second-claim"], surface.SOURCE_RECALL, session="a")
    assert surface.summarize(session="a").surfaced == 2
