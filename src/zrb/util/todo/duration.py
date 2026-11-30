"""Duration string parsing and formatting (e.g. `1h30m` ↔ 5400 seconds)."""

from __future__ import annotations

import re

_PARSE_UNITS = {"M": 2592000, "w": 604800, "d": 86400, "h": 3600, "m": 60, "s": 1}
_FORMAT_UNITS = [
    ("w", 604800),
    ("d", 86400),
    ("h", 3600),
    ("m", 60),
    ("s", 1),
]
_UNIT_LETTERS = "".join(_PARSE_UNITS)
_UNIT_CHOICES = "s, m, h, d, w, or M for months"
_DURATION_PART = re.compile(rf"(\d+)([{_UNIT_LETTERS}])\s*")
_DURATION_PATTERN = re.compile(rf"(?:{_DURATION_PART.pattern})+")


def add_duration(duration1: str, duration2: str) -> str:
    """Add two duration strings and return the result in canonical form."""
    return format_duration(parse_duration(duration1) + parse_duration(duration2))


def parse_duration(duration: str, source: str = "") -> int:
    """Parse a duration string like `1w2d3h` into total seconds.

    The whole string must match: one or more whole-number counts, each followed
    by a unit (`s`, `m`, `h`, `d`, `w`, or `M` for months, 2592000 seconds),
    with spaces allowed between the counts (`1h 30m`). `0` and the empty string
    are zero seconds. A fractional count (`1.5d`) and a sign (`-30m`) are
    refused rather than rounded or read as positive, and so is any suffix the
    grammar does not cover (`1month`), because a duration that silently reads
    as something shorter than it says is worse than one that fails.

    `source` names where the value came from — a setting, an input — so a
    refusal can point at it.
    """
    text = duration.strip()
    if text in ("", "0"):
        return 0
    if not _DURATION_PATTERN.fullmatch(text):
        origin = f" from {source}" if source else ""
        raise ValueError(
            f"Invalid duration {duration!r}{origin}: expected whole-number "
            f"counts each followed by a unit ({_UNIT_CHOICES}), like '30d', "
            "'1h30m' or '1h 30m'; use '0' for no time."
        )
    return sum(
        int(value) * _PARSE_UNITS[unit] for value, unit in _DURATION_PART.findall(text)
    )


def format_duration(total_seconds: int) -> str:
    """Format total seconds into a compact duration string (`0s` for zero)."""
    result = []
    for unit, value_in_seconds in _FORMAT_UNITS:
        if total_seconds >= value_in_seconds:
            amount, total_seconds = divmod(total_seconds, value_in_seconds)
            result.append(f"{amount}{unit}")
    return "".join(result) if result else "0s"
