"""Cue search: which active facts have a stored name written out in a text."""

from __future__ import annotations

import re
from collections.abc import Collection
from functools import lru_cache

from zrb.llm.contracts.memory.search_fact import (
    get_fact_index,
    get_today_date,
    is_fact_visible,
)
from zrb.llm.contracts.memory.search_hit import Hit, build_fact_hit
from zrb.llm.contracts.memory.search_index import (
    FactIndex,
    IndexedFact,
    extract_cue_candidates,
)
from zrb.llm.contracts.memory.search_score import CUE_TERM

# What a stored name is made of beyond letters and digits. `-` joins the words of
# one name and `_` and `.` join the parts of one file or module, so a name that
# stops at a letter would stop at the beginning of the next name instead.
# `\w` rather than `a-z`: a name is written in whatever script its author uses, and
# an ASCII class reads `café` as the end of a name and lets it match `caféteria`.
_NAME_CHARS = r"\w.-"


def cue_hits(
    text: str,
    skip: Collection[str] = (),
    limit: int | None = None,
    *,
    closed_set_only: bool = False,
    active_scope: str | None = None,
) -> list[Hit]:
    """Active facts whose stored name appears in *text* as a whole name.

    Uses the inverted cue index to shortlist candidate facts before confirming
    each stored cue as a whole name (punctuation included), so tool-call lookup
    stays fast on large stores while keeping `staging-ssh` distinct from
    `staging-ssh-port` and `café` distinct from `caféteria`. When
    *closed_set_only* is True, only exhaustive (`closed_set`) facts match.
    """
    haystack = text.lower()
    if not haystack.strip():
        return []
    index = get_fact_index(include_retired=False, include_bodies=False)
    today_date = get_today_date()
    matched = []
    for doc in _shortlist_cue_docs(index, haystack):
        fact = doc.fact
        if fact.id in skip or (closed_set_only and not fact.closed_set):
            continue
        if not is_fact_visible(fact, today_date, active_scope):
            continue
        shared = sum(1 for cue in fact.cues if _is_cue_in(cue, haystack))
        if shared:
            matched.append((shared, fact))
    matched.sort(key=lambda item: (-item[0], item[1].id))
    hits = [build_fact_hit(fact, float(shared * CUE_TERM)) for shared, fact in matched]
    return hits if limit is None else hits[:limit]


def _shortlist_cue_docs(index: FactIndex, haystack: str) -> list[IndexedFact]:
    """Narrow cue matching to facts whose cue appears in extracted candidates."""
    indices: set[int] = set()
    for cand in extract_cue_candidates(haystack):
        indices.update(index.cue_exact.get(cand, ()))
    for cue, postings in index.cue_exact.items():
        if " " in cue and cue in haystack:
            indices.update(postings)
    return [index.docs[idx] for idx in indices]


def _is_cue_in(cue: str, haystack: str) -> bool:
    """Whether *cue* appears in the already-lowered *haystack* as one whole name."""
    return _compile_cue_pattern(cue.lower()).search(haystack) is not None


@lru_cache(maxsize=2048)
def _compile_cue_pattern(cue: str) -> re.Pattern[str]:
    r"""*cue* as a pattern that matches it whole, name characters included.

    A cue is one name: `staging-ssh` must not fire on `/work/staging-ssh-port`,
    which is a different name, because the claim it would bring is about
    something the call did not touch. `\w` in a text pattern is Unicode-aware, so
    a name outside ASCII ends where its own letters end. A trailing `.` counts
    as part of a longer name only when followed by another name character (so
    `.env` never matches `.env.local`, while `"edit .env."` still matches).
    """
    return re.compile(rf"(?<![{_NAME_CHARS}]){re.escape(cue)}(?![\w-]|\.(?=[\w-]))")
