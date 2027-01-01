"""Search over the store: pointers, not payloads.

A result is the claim and the path that holds it, never the body. The body is
evidence and can be a page; a search that returned bodies would spend a turn's
context on something the model may not need, and would put text nobody has read
back into the prompt.

Ranking uses language-agnostic BM25/IDF over an in-memory inverted index, with
Unicode/identifier tokenization and guarded character 4-grams (tokens of at
least five characters, plus CJK bigrams) — no English-only stopword table, no
stemmer and no SQLite. Corpus IDF naturally downweights frequent words in any
language. A claim and its cues are one subject surface (a name in both counts
once); tags and bodies add secondary evidence. Subject-only callers pass
``include_body=False`` so evidence bodies never enter the per-prompt recall path.

This module is the entry point; each source has its own module: `search_fact`,
`search_diary`, `search_log`, `search_cue` (names in a text) and `search_match`
(the subject test behind recall).
"""

from __future__ import annotations

from collections.abc import Collection
from datetime import date, datetime

from zrb.llm.contracts.memory.model import parse_stamp
from zrb.llm.contracts.memory.search_cue import cue_hits  # noqa: F401 -- re-exported
from zrb.llm.contracts.memory.search_diary import find_diary_hits
from zrb.llm.contracts.memory.search_fact import (
    find_fact_hits,
    get_fact_index,
    get_today_date,
    is_fact_visible,
)
from zrb.llm.contracts.memory.search_hit import (  # noqa: F401 -- re-exported
    RESULT_CONTRACT,
    WITHHELD_CLAIM,
    Hit,
)
from zrb.llm.contracts.memory.search_index import (
    FactIndex,
    distinct_tokens,
    extract_cue_candidates,
    extract_ngrams,
    is_cjk_bigram,
)
from zrb.llm.contracts.memory.search_log import find_log_hits
from zrb.llm.contracts.memory.search_match import (  # noqa: F401 -- re-exported
    has_exact_cue_or_id_match,
    is_matching_subject,
)

DEFAULT_LIMIT = 10
MAX_SUGGESTIONS = 5

SCOPE_FACTS = "facts"
SCOPE_DIARY = "diary"
SCOPE_LOG = "log"
SCOPE_ALL = "all"
SCOPE_RETIRED = "retired"
SCOPES = (SCOPE_FACTS, SCOPE_DIARY, SCOPE_LOG, SCOPE_ALL, SCOPE_RETIRED)

_SUGGEST_TOKEN_WEIGHT = 4
_SUGGEST_MIN_SCORE = 2


def search(
    query: str,
    scope: str = SCOPE_FACTS,
    limit: int = DEFAULT_LIMIT,
    *,
    include_body: bool = True,
    active_scope: str | None = None,
    skip: Collection[str] = (),
) -> list[Hit]:
    """The best *limit* hits for *query* in *scope*, best first."""
    if scope not in SCOPES:
        raise ValueError(f"scope is one of {', '.join(SCOPES)}; {scope!r} is not.")
    q_tokens = terms(query)
    q_cues = extract_cue_candidates(query)
    if not q_tokens and not q_cues:
        return []
    hits = _collect_hits(scope, q_tokens, q_cues, include_body, active_scope)
    if skip:
        hits = [hit for hit in hits if hit.id not in skip]
    hits.sort(key=_best_first)
    return hits[:limit] if limit > 0 else []


def format_hits(query: str, hits: list[Hit], *, active_scope: str | None = None) -> str:
    """The result as the model reads it: a summary, then one line per hit."""
    if not hits:
        suggestions = suggest(query, active_scope=active_scope)
        head = (
            f"No claim matches {query!r}. This is not proof the subject was never "
            "known: try the words a claim about it would use."
        )
        if suggestions:
            return f"{head}\nDid you mean: {', '.join(suggestions)}"
        return head
    lines = [
        f"{len(hits)} claim(s) for {query!r}, best first:",
        RESULT_CONTRACT,
        *(hit.line() for hit in hits),
    ]
    return "\n".join(lines)


def suggest(
    query: str, limit: int = MAX_SUGGESTIONS, *, active_scope: str | None = None
) -> list[str]:
    """Ids sharing tokens or guarded 4-grams with *query*, strongest first."""
    q_tokens = terms(query)
    if not q_tokens:
        return []
    index = get_fact_index(include_retired=True, include_bodies=False)
    scores = _score_suggestions(index, q_tokens)
    today_date = get_today_date()
    ranked = sorted(
        (
            (score, index.docs[idx].fact.id)
            for idx, score in scores.items()
            if score >= _SUGGEST_MIN_SCORE
            and is_fact_visible(index.docs[idx].fact, today_date, active_scope)
        ),
        key=lambda item: (-item[0], item[1]),
    )
    return [fact_id for _score, fact_id in ranked[:limit]]


def terms(query: str) -> list[str]:
    """The distinct Unicode/identifier tokens of *query* in order of appearance.

    Splits camelCase, snake_case, kebab-case and path segments while preserving
    compound tokens. Uses no English-only stopword list: corpus IDF downweights
    frequent words in any language instead.
    """
    return distinct_tokens(query)


def _collect_hits(
    scope: str,
    q_tokens: list[str],
    q_cues: set[str],
    include_body: bool,
    active_scope: str | None,
) -> list[Hit]:
    hits: list[Hit] = []
    if scope in (SCOPE_FACTS, SCOPE_ALL):
        hits += find_fact_hits(
            q_tokens,
            q_cues,
            active_only=True,
            include_body=include_body,
            active_scope=active_scope,
        )
    if scope in (SCOPE_DIARY, SCOPE_ALL):
        hits += find_diary_hits(q_tokens, active_only=True, include_body=include_body)
    if scope in (SCOPE_LOG, SCOPE_ALL):
        hits += find_log_hits(q_tokens, active_scope=active_scope)
    if scope == SCOPE_RETIRED:
        hits += find_fact_hits(
            q_tokens,
            q_cues,
            active_only=False,
            retired_only=True,
            include_body=include_body,
            active_scope=active_scope,
        )
        hits += find_diary_hits(
            q_tokens, active_only=False, retired_only=True, include_body=include_body
        )
    return hits


def _score_suggestions(index: FactIndex, q_tokens: list[str]) -> dict[int, int]:
    scores: dict[int, int] = {}
    for tok in q_tokens:
        for idx in index.subject_postings.get(tok, ()):
            scores[idx] = scores.get(idx, 0) + _SUGGEST_TOKEN_WEIGHT
    single_cjk_grams = _collect_single_cjk_bigrams(q_tokens)
    for gram in extract_ngrams(q_tokens):
        weight = 2 if gram in single_cjk_grams else 1
        for idx in index.ngram_postings.get(gram, ()):
            scores[idx] = scores.get(idx, 0) + weight
    return scores


def _collect_single_cjk_bigrams(q_tokens: list[str]) -> set[str]:
    result: set[str] = set()
    for tok in q_tokens:
        grams = extract_ngrams((tok,))
        if len(grams) == 1:
            gram = next(iter(grams))
            if is_cjk_bigram(gram):
                result.add(gram)
    return result


def _best_first(hit: Hit) -> tuple[float, float, str]:
    """Score, then recency, then id: a tie is broken by what is newer, never by
    where the file happens to sit in the directory."""
    return (-hit.score, -_to_timestamp(hit.updated), hit.id)


def _to_timestamp(value: str) -> float:
    """*value* as a sortable number; an unreadable stamp sorts oldest."""
    moment: datetime | None = parse_stamp(value)
    if moment is not None:
        return moment.timestamp()
    try:
        return datetime.combine(
            date.fromisoformat(value), datetime.min.time()
        ).timestamp()
    except ValueError:
        return 0.0
