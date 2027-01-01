"""How a stored fact scores against a query: BM25/IDF over one subject surface.

A claim, its cues and its id are one subject surface, so a name kept in `cues`
scores the same as one in `claim` and repeating it in both counts once. Tags and
bodies add secondary evidence.
"""

from __future__ import annotations

from dataclasses import dataclass

from zrb.llm.contracts.memory.search_index import FactIndex, IndexedFact, bm25_tf

ID_MATCH = 100
CLAIM_TERM = 10
# A cue is the exact name the claim is about, kept because the sentence could not
# hold it. It names the subject as squarely as the claim does, so it scores the
# same — a fact is not second-class because its name lives in `cues`.
CUE_TERM = CLAIM_TERM
TAG_TERM = 5
BODY_TERM = 1
LOG_TERM = 1
NGRAM_TERM = 2.5


@dataclass(frozen=True)
class FactQuery:
    """A query prepared for scoring against one fact index."""

    tokens: list[str]
    cues: set[str]
    idfs: dict[str, float]
    include_body: bool


def score_fact_doc(
    doc: IndexedFact, index: FactIndex, query: FactQuery, ngram_weight: float
) -> float:
    fact = doc.fact
    if fact.id.lower() in query.cues:
        return float(ID_MATCH)
    score = 0.0
    for tok in query.tokens:
        score += score_fact_token(doc, index, tok, query.idfs[tok], query.include_body)
    if ngram_weight > 0.0:
        score += ngram_weight * NGRAM_TERM
    if score == 0.0:
        exact_cues = sum(1 for cue in fact.cues if cue.lower() in query.cues)
        if exact_cues:
            return float(exact_cues * CUE_TERM)
    return score


def score_fact_token(
    doc: IndexedFact,
    index: FactIndex,
    tok: str,
    idf: float,
    include_body: bool,
) -> float:
    """Per-token BM25/IDF score: claim and cue share one subject surface."""
    total = 0.0
    # Claims are single sentences, so claim/cue use tf-saturation + IDF without
    # sentence length jitter, preserving recency tie-breaks on equal matches.
    if tok in doc.claim_tf:
        total += saturate_tf(doc.claim_tf[tok]) * idf * CLAIM_TERM
    elif tok in doc.cue_tf:
        total += saturate_tf(doc.cue_tf[tok]) * idf * CUE_TERM
    elif tok in doc.id_tf:
        total += saturate_tf(doc.id_tf[tok]) * idf * CLAIM_TERM
    if tok in doc.tag_tf:
        total += saturate_tf(doc.tag_tf[tok]) * idf * TAG_TERM
    if include_body and doc.body_tf and tok in doc.body_tf:
        total += (
            bm25_tf(doc.body_tf[tok], doc.body_len or 1, index.avg_body_len)
            * idf
            * BODY_TERM
        )
    return total


def saturate_tf(tf: int) -> float:
    """BM25 term-frequency saturation with B=0 (no length bias on short fields)."""
    return bm25_tf(tf, 1, 1.0)
