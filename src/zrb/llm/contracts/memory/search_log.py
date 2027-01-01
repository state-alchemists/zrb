"""Log search: one point per query token found in a day-log line."""

from __future__ import annotations

import os

from zrb.llm.contracts.memory import paths, store
from zrb.llm.contracts.memory.scope import (
    extract_log_line_scope,
    is_scope_inherited,
)
from zrb.llm.contracts.memory.search_hit import Hit, build_log_hit
from zrb.llm.contracts.memory.search_index import tokenize
from zrb.llm.contracts.memory.search_score import LOG_TERM


def find_log_hits(q_tokens: list[str], *, active_scope: str | None = None) -> list[Hit]:
    hits: list[Hit] = []
    for day in _list_log_days():
        for line in store.log_lines(day):
            if not _is_line_in_scope(line, active_scope):
                continue
            line_toks = set(tokenize(line))
            score = sum(LOG_TERM for tok in q_tokens if tok in line_toks)
            if score:
                hits.append(build_log_hit(day, line, float(score)))
    return hits


def _is_line_in_scope(line: str, active_scope: str | None) -> bool:
    return active_scope is None or is_scope_inherited(
        extract_log_line_scope(line), active_scope
    )


def _list_log_days() -> list[str]:
    try:
        names = sorted(os.listdir(paths.log_dir()), reverse=True)
    except OSError:
        return []
    return [name.removesuffix(".md") for name in names if name.endswith(".md")]
