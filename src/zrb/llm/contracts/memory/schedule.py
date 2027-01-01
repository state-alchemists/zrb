"""Day-granularity scheduling for memory entries (``when`` and ``until``).

Replaces 5-field cron expressions with day-level matchers so opening a session
at any hour on Monday still activates a ``when: mon`` memory, and entries past
``until: YYYY-MM-DD`` stop auto-injecting cleanly.
"""

from __future__ import annotations

import calendar
import fnmatch
import re
from datetime import date

_WEEKDAYS = {
    "mon": 0,
    "monday": 0,
    "tue": 1,
    "tuesday": 1,
    "wed": 2,
    "wednesday": 2,
    "thu": 3,
    "thursday": 3,
    "fri": 4,
    "friday": 4,
    "sat": 5,
    "saturday": 5,
    "sun": 6,
    "sunday": 6,
}

_KEYWORDS = frozenset({"weekday", "weekend", "month-start", "month-end"})
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DATE_GLOB_RE = re.compile(r"^(?:\*|\d{4})-(?:\*|\d{2})(?:-(?:\*|\d{2}))?$")


def parse_iso_date(value: str) -> date | None:
    """Parse ``YYYY-MM-DD`` into a `date`, or return ``None``."""
    text = value.strip()
    if not _ISO_DATE_RE.match(text):
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def until_error(until: str | None) -> str | None:
    """Validate optional ``until`` expiry date, or return ``None`` when valid."""
    if not until or not until.strip():
        return None
    if parse_iso_date(until) is None:
        return f"`until` must be a valid ISO date YYYY-MM-DD ({until!r} is not)."
    return None


def normalize_when(
    when: tuple[str, ...] | list[str] | str | None,
) -> tuple[str, ...]:
    """Normalize comma-separated or sequence ``when`` values into canonical tokens."""
    if when is None:
        return ()
    raw_items = when.split(",") if isinstance(when, str) else list(when)
    cleaned: list[str] = []
    for item in raw_items:
        token = item.strip().lower()
        if not token:
            continue
        if token in _WEEKDAYS:
            token = token[:3]
        if token not in cleaned:
            cleaned.append(token)
    return tuple(cleaned)


def when_error(when: tuple[str, ...] | list[str] | str | None) -> str | None:
    """Validate optional ``when`` day-level matcher tokens."""
    for token in normalize_when(when):
        problem = _when_token_error(token)
        if problem is not None:
            return problem
    return None


def is_expired(until: str, today: date) -> bool:
    """Whether *until* is set and *today* is strictly past it."""
    if not until or not until.strip():
        return False
    limit = parse_iso_date(until)
    return limit is not None and today > limit


def is_when_matching(when: tuple[str, ...], today: date) -> bool:
    """Whether at least one matcher in *when* matches *today*."""
    if not when:
        return False
    iso = today.isoformat()
    ym = iso[:7]
    last_day = calendar.monthrange(today.year, today.month)[1]
    return any(_is_token_matching(token, today, iso, ym, last_day) for token in when)


def _when_token_error(token: str) -> str | None:
    if token in _WEEKDAYS or token in _KEYWORDS:
        return None
    if ".." in token:
        parts = token.split("..")
        if len(parts) != 2:
            return f"Invalid `when` range {token!r}: expected YYYY-MM-DD..YYYY-MM-DD."
        start = parse_iso_date(parts[0])
        end = parse_iso_date(parts[1])
        if start is None or end is None or start > end:
            return f"Invalid `when` range {token!r}: start must be <= end ISO dates."
        return None
    if parse_iso_date(token) is not None or _is_valid_date_glob(token):
        return None
    return (
        f"Unsupported `when` matcher {token!r}. Use day names (mon..sun), "
        "weekday, weekend, month-start, month-end, YYYY-MM-DD, "
        "YYYY-MM-DD..YYYY-MM-DD or date globs like '*-12-*'."
    )


def _is_valid_date_glob(token: str) -> bool:
    if not _DATE_GLOB_RE.match(token):
        return False
    parts = token.split("-")
    year = _parse_glob_int(parts[0], date.min.year, date.max.year)
    month = _parse_glob_int(parts[1], 1, 12)
    if year == -1 or month == -1:
        return False
    if len(parts) < 3:
        return True
    max_day = 31 if month is None else calendar.monthrange(year or 2024, month)[1]
    return _parse_glob_int(parts[2], 1, max_day) != -1


def _parse_glob_int(raw: str, low: int, high: int) -> int | None:
    """Return parsed int if within ``[low, high]``, ``None`` for ``*``, or ``-1``."""
    if raw == "*":
        return None
    value = int(raw)
    return value if low <= value <= high else -1


def _is_token_matching(
    token: str, today: date, iso: str, ym: str, last_day: int
) -> bool:
    if token in _WEEKDAYS:
        return today.weekday() == _WEEKDAYS[token]
    if token == "weekday":
        return today.weekday() < 5
    if token == "weekend":
        return today.weekday() >= 5
    if token == "month-start":
        return today.day <= 3
    if token == "month-end":
        return today.day >= last_day - 2
    if ".." in token:
        start_s, end_s = token.split("..", 1)
        start = parse_iso_date(start_s)
        end = parse_iso_date(end_s)
        return start is not None and end is not None and start <= today <= end
    if token in (iso, ym):
        return True
    if "*" not in token:
        return False
    if token.count("-") == 1:
        return fnmatch.fnmatchcase(ym, token)
    return token.count("-") == 2 and fnmatch.fnmatchcase(iso, token)
