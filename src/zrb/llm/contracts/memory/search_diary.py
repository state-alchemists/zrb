"""Diary search: claim tokens, optional body tokens and guarded 4-grams."""

from __future__ import annotations

from zrb.llm.contracts.memory import store
from zrb.llm.contracts.memory.model import Diary
from zrb.llm.contracts.memory.search_hit import Hit, build_diary_hit
from zrb.llm.contracts.memory.search_index import (
    extract_ngrams,
    guarded_ngram_ratio,
    tokenize,
)
from zrb.llm.contracts.memory.search_score import BODY_TERM, CLAIM_TERM, NGRAM_TERM


def find_diary_hits(
    q_tokens: list[str],
    *,
    active_only: bool,
    retired_only: bool = False,
    include_body: bool = True,
) -> list[Hit]:
    hits: list[Hit] = []
    for entry in store.load_diaries(include_retired=not active_only).values():
        if retired_only and entry.is_active:
            continue
        if active_only and not entry.is_active:
            continue
        score = score_diary(q_tokens, entry, include_body=include_body)
        if score > 0.0:
            hits.append(build_diary_hit(entry, round(score, 4)))
    return hits


def score_diary(q_tokens: list[str], entry: Diary, *, include_body: bool) -> float:
    claim_toks = set(tokenize(entry.claim))
    body_toks = set(tokenize(entry.body)) if include_body else set()
    score = sum(
        (CLAIM_TERM if tok in claim_toks else 0.0)
        + (BODY_TERM if tok in body_toks else 0.0)
        for tok in q_tokens
    )
    claim_ngrams = [
        frozenset(grams) for tok in claim_toks if (grams := extract_ngrams((tok,)))
    ]
    for tok in q_tokens:
        if tok not in claim_toks:
            score += guarded_ngram_ratio(tok, claim_ngrams) * NGRAM_TERM
    return score
