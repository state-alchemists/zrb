"""A term reaches its own tense and its own base form, and nothing else."""

import pytest

from zrb.llm.contracts.memory import search

_STAMP = "2026-12-24T10:00:00"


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
