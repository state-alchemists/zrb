"""The ids of calendar notes: a diary day (`YYYY-MM-DD`), a week (`YYYY-Www`), a year (`YYYY`)."""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta

_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_WEEK = re.compile(r"^\d{4}-W\d{2}$")
_YEAR = re.compile(r"^\d{4}$")


def date_error(day: str) -> str | None:
    """Why *day* cannot name a diary entry, or ``None`` when it can."""
    if not _DATE.match(day.strip()):
        return f"A diary entry's id is its date, `YYYY-MM-DD` ({day!r} is not)."
    try:
        datetime.strptime(day.strip(), "%Y-%m-%d")
    except ValueError:
        return f"{day!r} is not a real date."
    return None


def week_error(week: str) -> str | None:
    """Why *week* cannot name a week note, or ``None`` when it can.

    The shape is checked before the calendar: `2026-W54` is week-shaped and does
    not exist, and only `fromisocalendar` knows which years carry a week 53.
    """
    text = week.strip()
    if not _WEEK.match(text):
        return f"A week note's id is its ISO week, `YYYY-Www` ({week!r} is not)."
    try:
        date.fromisocalendar(int(text[:4]), int(text[6:]), 1)
    except ValueError:
        return f"{week!r} is not a real ISO week."
    return None


def year_error(year: str) -> str | None:
    """Why *year* cannot name a yearly rollup (`YYYY`), or ``None``."""
    text = year.strip()
    if not _YEAR.match(text):
        return f"A year note's id is `YYYY` ({year!r} is not)."
    try:
        date(int(text), 1, 1)
    except ValueError:
        return f"{year!r} is not a real calendar year."
    return None


def is_date_shaped(value: str) -> bool:
    """Whether *value* has a date's shape, valid or not.

    A malformed date (`2024-02-30`) must not fall through to the fact path: a
    date names a diary entry, and one that is not a date names nothing.
    """
    return bool(_DATE.match(value.strip()))


def iso_week(day: str) -> str:
    """The ISO week a `YYYY-MM-DD` day belongs to, as `YYYY-Www`.

    Taken from `isocalendar` rather than arithmetic, because the first days of
    January can belong to the previous year's last week.
    """
    year, week, _ = date.fromisoformat(day.strip()).isocalendar()
    return f"{year}-W{week:02d}"


def week_span(week: str) -> tuple[str, str]:
    """``(monday, sunday)`` of *week*, as `YYYY-MM-DD` strings."""
    monday = date.fromisocalendar(int(week[:4]), int(week[6:]), 1)
    return monday.isoformat(), (monday + timedelta(days=6)).isoformat()
