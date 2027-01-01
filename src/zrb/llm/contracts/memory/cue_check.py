"""Cues: the exact names a claim is about, and the closed sets a counting claim must list."""

from __future__ import annotations

import re
from collections.abc import Iterable

from zrb.llm.contracts.memory.channel_guard import channel_reason
from zrb.llm.contracts.memory.vocabulary import LINE_BREAKS, MAX_CUE_CHARS

_MAX_COUNTED_ITEMS = 25

# What a claim may count. Deliberately short: the things a claim would have to
# name for a later session to act on it; a broader list would refuse claims that
# are meant to stay general.
_ENUM_NOUNS = (
    "subdirector(?:y|ies)",
    "director(?:y|ies)",
    "folders?",
    "repos(?:itor(?:y|ies))?",
    "services?",
    "modules?",
    "packages?",
    "files?",
    "endpoints?",
    "tables?",
    "hosts?",
    "servers?",
    "envs?",
    "environments?",
    "projects?",
    "components?",
    "buckets?",
)
_NUMBER_WORDS = {
    "one": 1,
    "single": 1,
    "pair": 2,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
}
# A closed list rather than "any two words": `2 times when modules fail` is a
# duration followed by a clause, and reading it as a count of modules refuses a
# true claim and teaches the writer to stop counting anything.
_COUNT_QUALIFIERS = (
    "special",
    "extra",
    "other",
    "remaining",
    "affected",
    "broken",
    "failed",
    "protected",
    "private",
    "public",
    "shared",
    "missing",
)
# `six directories`, `3 services`, `two special modules`, `two of the services`.
_COUNT_PHRASE_RE = re.compile(
    r"\b(?:(\d{1,2})|(single|pair|one|two|three|four|five|six|seven|eight|nine|ten))\s+"
    r"(?:(?:" + "|".join(_COUNT_QUALIFIERS) + r")\s+)?"
    r"(?:of\s+(?:the\s+)?)?"
    r"(?:" + "|".join(_ENUM_NOUNS) + r")\b",
    re.IGNORECASE,
)


def cue_error(cues: tuple[str, ...], closed_set: bool, claim: str) -> str | None:
    """Why *cues* cannot ride with *claim*, or ``None`` when they can.

    A cue is an exact name a claim is about — a directory, a service, an id —
    kept where the next session can match it exactly. A claim that counts its
    members must list them: "six directories are special" gives the count and not
    the names. `closed_set` says the list is exhaustive, so a count that
    disagrees with the list is a claim that contradicts itself.

    The refusal happens before anything is written, because a stored count is one
    a later session cannot repair.
    """
    for cue in cues:
        problem = _single_cue_error(cue)
        if problem:
            return problem
    return _closed_set_error(cues, closed_set, claim)


def detect_declared_item_count(claim: str) -> int | None:
    """The number of items *claim* says it names, or ``None`` when it names none.

    Every count phrase is summed: "two directories and three services" names
    five things. A count of one counts, because "one directory is special" hides
    its name as "two are" does. Only a small total counts: "a thousand rows" is a
    scale, not a list a reader could enumerate.
    """
    total = 0
    for match in _COUNT_PHRASE_RE.finditer(claim):
        value = _read_count(match)
        if 1 <= value <= _MAX_COUNTED_ITEMS:
            total += value
    return total if 0 < total <= _MAX_COUNTED_ITEMS else None


def normalize_names(values: Iterable[str]) -> tuple[str, ...]:
    """*values* as exact names: stripped, empty dropped, first occurrence kept.

    The same name twice is one name; keeping the second would make a closed set's
    count disagree with its own list.
    """
    names: list[str] = []
    for value in values:
        cleaned = value.strip()
        if cleaned and cleaned not in names:
            names.append(cleaned)
    return tuple(names)


def _read_count(match: re.Match[str]) -> int:
    digits, word = match.group(1), match.group(2)
    if digits:
        return int(digits)
    return _NUMBER_WORDS.get((word or "").lower(), 0)


def _single_cue_error(cue: str) -> str | None:
    """Why one cue cannot be stored, or ``None`` when it can."""
    if not cue.strip():
        return "A cue is a name and this one is empty. Drop it, or send the name."
    if any(line_break in cue for line_break in LINE_BREAKS):
        return (
            f"The cue {cue!r} wraps. A cue is one name on one line; the evidence "
            "around it belongs in `body`."
        )
    if "," in cue:
        return (
            f"The cue {cue!r} holds a comma. A cue is one name, and the list is "
            "written comma-separated in the frontmatter, so a comma would split "
            "this name in two on the next read."
        )
    if len(cue) > MAX_CUE_CHARS:
        return (
            f"A cue is at most {MAX_CUE_CHARS} characters and {cue!r} is "
            f"{len(cue)}. A cue is a name, not a sentence."
        )
    # Only the channel: a name is written in whatever script its author uses.
    reason = channel_reason(cue)
    if reason:
        return (
            f"The cue {cue!r} cannot carry {reason}: it is prompt syntax, and a cue "
            "is one exact name. Wording is not judged here."
        )
    return None


def _closed_set_error(
    cues: tuple[str, ...], closed_set: bool, claim: str
) -> str | None:
    """Why the list and the claim disagree, or ``None`` when they do not."""
    if closed_set and not cues:
        return (
            "`closed_set=True` means the list is exhaustive, and no list was "
            "given. Pass every exact member in `cues`, or drop `closed_set` and "
            "let the claim stand as a general statement."
        )
    expected = detect_declared_item_count(claim)
    if expected is None:
        return None
    if not closed_set:
        return (
            f"The claim counts {expected} items, so its list is a closed set: pass "
            f"all {expected} names in `cues` with `closed_set=True`, or make the "
            "claim stop counting. A count whose names the block does not show is a "
            "count a later session cannot act on."
        )
    return _count_mismatch_error(cues, expected)


def _count_mismatch_error(cues: tuple[str, ...], expected: int) -> str | None:
    if len(cues) == expected:
        return None
    difference = abs(len(cues) - expected)
    direction = "few" if len(cues) < expected else "many"
    return (
        f"The claim counts {expected} items and `cues` lists {len(cues)} "
        f"({', '.join(cues)}): {difference} too {direction}. A closed set has "
        "to match its own count exactly, or a reader cannot tell what the set "
        "is."
    )
