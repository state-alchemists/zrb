"""Fact search: the cached fact index, which facts may surface, and their hits."""

from __future__ import annotations

from datetime import date

from zrb.llm.contracts.memory import store
from zrb.llm.contracts.memory.model import Fact
from zrb.llm.contracts.memory.schedule import is_expired, parse_iso_date
from zrb.llm.contracts.memory.scope import is_scope_inherited
from zrb.llm.contracts.memory.search_hit import Hit, build_fact_hit
from zrb.llm.contracts.memory.search_index import (
    FactIndex,
    FactIndexCache,
    corpus_idf,
    extract_ngrams,
)
from zrb.llm.contracts.memory.search_score import FactQuery, score_fact_doc

_index_cache = FactIndexCache()


def find_fact_hits(
    q_tokens: list[str],
    q_cues: set[str],
    *,
    active_only: bool,
    retired_only: bool = False,
    include_body: bool = True,
    active_scope: str | None = None,
) -> list[Hit]:
    index = get_fact_index(include_retired=not active_only, include_bodies=include_body)
    if not index.doc_count:
        return []
    candidates, ngram_scores = index.candidate_indices(
        q_tokens, q_cues, extract_ngrams(q_tokens), include_body=include_body
    )
    if not candidates:
        return []
    idfs = {tok: corpus_idf(index.doc_count, index.df[tok]) for tok in q_tokens}
    query = FactQuery(q_tokens, q_cues, idfs, include_body)
    today_date = get_today_date() if active_only else None
    hits: list[Hit] = []
    for idx in candidates:
        doc = index.docs[idx]
        if not _is_in_requested_status(doc.fact, active_only, retired_only):
            continue
        if not is_fact_visible(doc.fact, today_date, active_scope):
            continue
        score = score_fact_doc(doc, index, query, ngram_scores.get(idx, 0.0))
        if score > 0.0:
            hits.append(build_fact_hit(doc.fact, round(score, 4)))
    return hits


def get_fact_index(*, include_retired: bool, include_bodies: bool) -> FactIndex:
    directory, version, facts = store.load_facts_snapshot(
        include_retired=include_retired, include_bodies=include_bodies
    )
    return _index_cache.get(
        directory,
        version,
        facts,
        include_retired=include_retired,
        include_bodies=include_bodies,
    )


def get_today_date() -> date | None:
    return parse_iso_date(store.today())


def is_fact_visible(
    fact: Fact, today_date: date | None, active_scope: str | None
) -> bool:
    """Whether *fact* is in the asker's scope and has not expired on *today_date*."""
    if active_scope is not None and not is_scope_inherited(fact.scope, active_scope):
        return False
    return today_date is None or not is_expired(fact.until, today_date)


def _is_in_requested_status(fact: Fact, active_only: bool, retired_only: bool) -> bool:
    if retired_only and fact.is_active:
        return False
    return fact.is_active or not active_only
