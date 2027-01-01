"""Whether a hit is about what a query names: the subject test behind recall."""

from __future__ import annotations

from collections.abc import Iterable

from zrb.llm.contracts.memory.search_hit import Hit
from zrb.llm.contracts.memory.search_index import (
    distinct_tokens,
    extract_cue_candidates,
    extract_ngrams,
    guarded_ngram_ratio,
    tokenize,
)


def is_matching_subject(query: str, hit: Hit) -> bool:
    """Whether *hit* names the subject in its id, claim, cues or tags — not its body.

    A body match says the subject is mentioned somewhere in the evidence, which
    is enough for a search the model asked for and not enough to spend a turn's
    context on unasked: recall fires on what a claim is *about*. A cue is exactly
    that — the name the claim was stored about, kept because the sentence could
    not hold it.
    """
    if has_exact_cue_or_id_match(query, hit):
        return True
    q_tokens = distinct_tokens(query)
    if not q_tokens:
        return False
    subject_tokens = set(
        tokenize(f"{hit.id} {hit.claim} {' '.join(hit.cues)} {' '.join(hit.tags)}")
    )
    if any(tok in subject_tokens for tok in q_tokens):
        return True
    word_ngrams = _collect_subject_ngrams(subject_tokens, hit.cues)
    return any(guarded_ngram_ratio(tok, word_ngrams) > 0.0 for tok in q_tokens)


def has_exact_cue_or_id_match(query: str, hit: Hit) -> bool:
    """Whether *query* directly names *hit*'s exact id or one of its stored cues."""
    candidates = extract_cue_candidates(query)
    if not candidates:
        return False
    if hit.id.lower() in candidates:
        return True
    return any(cue.lower() in candidates for cue in hit.cues)


def _collect_subject_ngrams(
    subject_tokens: Iterable[str], cues: Iterable[str]
) -> list[frozenset[str]]:
    sources = dict.fromkeys([*subject_tokens, *(cue.lower() for cue in cues)])
    return [
        frozenset(grams) for source in sources if (grams := extract_ngrams((source,)))
    ]
