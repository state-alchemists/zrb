"""Fuzzy-ranked completions over a list of candidate strings."""

from __future__ import annotations

import os
from collections.abc import Iterable

from prompt_toolkit.completion import Completion

from zrb.util.match import fuzzy_match

_MAX_FUZZY_COMPLETIONS = 20


def complete_fuzzy(
    text: str,
    candidates: list[str],
    only_files: bool = False,
    display_meta: str | None = None,
) -> Iterable[Completion]:
    """The best matches for *text*, lowest score first; directories are skipped
    when *only_files* is set."""
    matches = []
    for candidate in candidates:
        if only_files and candidate.endswith(os.sep):
            continue
        is_match, score = fuzzy_match(candidate, text)
        if is_match:
            matches.append((score, candidate))
    matches.sort(key=lambda match: match[0])
    for _, candidate in matches[:_MAX_FUZZY_COMPLETIONS]:
        yield Completion(
            candidate, start_position=-len(text), display_meta=display_meta
        )
