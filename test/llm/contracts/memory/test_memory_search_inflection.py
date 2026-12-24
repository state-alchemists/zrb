"""A term reaches its own tense and its own base form, and nothing else."""

import pytest

from zrb.config.config import CFG
from zrb.llm.contracts.memory import paths, search, store
from zrb.llm.contracts.memory.model import Diary, Fact

_STAMP = "2026-12-24T10:00:00"


@pytest.fixture
def store_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(CFG, "LLM_MEMORY_DIR", str(tmp_path / "memory"), raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_GIT_ENABLED", False, raising=False)
    paths.ensure_store()
    return tmp_path / "memory"


def _save(**fields):
    fields.setdefault("updated", _STAMP)
    store.save_fact(Fact(**fields))


def _a_claim_saying(claim: str) -> search.Hit:
    return search.Hit(
        kind="fact",
        id="some-claim",
        claim=claim,
        path="facts/some-claim.md",
        updated=_STAMP,
        score=10,
    )


@pytest.mark.parametrize(
    "query, claim",
    [
        ("merge", "the merged branch"),
        ("merge", "she is merging them"),
        ("merged", "how to merge it"),
        ("merging", "a merge of two branches"),
        ("merging", "the merged branch"),
        ("files", "one file at a time"),
        ("notes", "the noted exception"),
    ],
)
def test_a_query_reaches_the_forms_its_subject_takes(query, claim):
    assert search.is_matching_subject(query, _a_claim_saying(claim))


@pytest.mark.parametrize(
    "query, claim",
    [
        ("merge", "the merger is done"),
        ("notes", "it is not there"),
        ("notes", "the stats are wrong"),
        ("api", "the capital of France"),
    ],
)
def test_a_query_does_not_reach_a_different_word(query, claim):
    assert not search.is_matching_subject(query, _a_claim_saying(claim))


def test_the_ranking_path_reaches_a_claim_written_in_another_tense(store_dir):
    """The filter and the ranker are one rule, and a pre-check in front is neither.

    The reviewer's own trigger: a query saying `merging` never reached a claim
    saying `merged`, because a substring test answered before the pattern was
    asked. Every test above passed while the ordinary search returned nothing.
    """
    _save(
        id="release-merge",
        claim="The release merged after the macOS job went green.",
    )
    assert [hit.id for hit in search.search("what is merging")] == ["release-merge"]


def test_a_day_and_a_log_line_reach_a_tense_the_query_did_not_use(store_dir):
    """The same gate sat in front of both other scopes."""
    store.save_diary(
        Diary(
            id="2026-12-20",
            claim="The release merged at noon.",
            updated="2026-12-20",
        )
    )
    store.append_log("Merging took all morning", day="2026-12-20")
    kinds = {hit.kind for hit in search.search("merging", scope="all")}
    assert kinds == {"diary", "log"}
