"""Scoring a name against a typed pattern the way a fuzzy file finder does.

Every whitespace- or path-separated token has to appear, in order; a token
found as a subsequence still matches but scores worse, and one starting at a
word boundary scores better. Ranking candidates by the score is the caller's.
"""

import os
import re

_BOUNDARY_BONUS = 20.0
_SUBSEQUENCE_PENALTY = 10.0
_SEPARATORS = {os.path.sep, "/", "_", "-", ".", " "}


def fuzzy_match(text: str, pattern: str) -> tuple[bool, float]:
    """
    Match text against a pattern using a fuzzy search algorithm similar to VSCode's Ctrl+P.

    The pattern is split into tokens by whitespace and path separators.
    Each token must be found in the text (in order).

    Args:
        text: The string to search in.
        pattern: The search pattern (e.g., "src main" or "util/io").

    Returns:
        A tuple (matched, score).
        - matched: True if the pattern matches the text.
        - score: A float representing the match quality (lower is better).
    """
    tokens = _split_pattern(pattern)
    if not tokens:
        return True, 0.0
    text_cmp = text.lower()
    last_pos = 0
    score = 0.0
    for token in tokens:
        token_match = _score_token(text_cmp, token, last_pos)
        if token_match is None:
            return False, 0.0
        token_score, last_pos = token_match
        score += token_score
    # Tie-breaker: prefer shorter text
    return True, score + 0.01 * len(text)


def _split_pattern(pattern: str) -> list[str]:
    return [
        t.lower()
        for t in re.split(rf"[{re.escape(os.path.sep)}/\s]+", pattern.strip())
        if t
    ]


def _score_token(text_cmp: str, token: str, last_pos: int) -> tuple[float, int] | None:
    """The token's score and the position after it, or `None` if it is absent."""
    idx = text_cmp.find(token, last_pos)
    if idx != -1:
        is_boundary = idx == 0 or text_cmp[idx - 1] in _SEPARATORS
        token_score = float(idx) - (_BOUNDARY_BONUS if is_boundary else 0.0)
        return token_score, idx + len(token)
    subsequence_range = _find_subsequence_range(text_cmp, token, last_pos)
    if subsequence_range is None:
        return None
    pos, end_pos = subsequence_range
    return float(pos) + _SUBSEQUENCE_PENALTY + (0.1 * len(token)), end_pos


def _find_subsequence_range(
    hay: str, needle: str, start: int = 0
) -> tuple[int, int] | None:
    """Locate *needle* in *hay* as a subsequence starting at *start*.

    Returns `(start_index, end_index)`, where `end_index` is one past the last
    matched character.
    """
    if not needle:
        return start, start
    i = start
    j = 0
    first_pos = None
    while i < len(hay) and j < len(needle):
        if hay[i] == needle[j]:
            if first_pos is None:
                first_pos = i
            j += 1
        i += 1

    if j == len(needle) and first_pos is not None:
        return first_pos, i
    return None
