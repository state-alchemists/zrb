"""The `/usage` periods, and the records each one selects."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

from zrb.llm.contracts.shared.usage_log import UsageRecord, read_records
from zrb.llm.orchestration.custom_command.session_state import get_ui_session_name
from zrb.util.string.name import get_conversation_key

if TYPE_CHECKING:
    from zrb.llm.presentation.ui.any_ui import AnyUI

PERIODS = ("session", "today", "week", "all")
DEFAULT_PERIOD = "all"
_WEEK_DAYS = 7


@dataclass(frozen=True)
class _Window:
    """The bounds the usage log is read with."""

    since: datetime | None = None
    session_key: str | None = None


def read_period_records(
    period: str, ui: "AnyUI | None"
) -> tuple[list[UsageRecord], str]:
    """The records for *period* and the label that names it."""
    now = datetime.now(timezone.utc)
    if period == "today":
        window, label = _Window(since=_get_local_midnight(now)), "today"
    elif period == "week":
        since = now - timedelta(days=_WEEK_DAYS)
        window, label = _Window(since=since), f"the last {_WEEK_DAYS} days"
    elif period == "all":
        window, label = _Window(), "every recorded run"
    else:
        window, label = _get_session_window(ui, now)
    records = read_records(since=window.since, session_key=window.session_key)
    return records, label


def _get_session_window(ui: "AnyUI | None", now: datetime) -> tuple[_Window, str]:
    session = get_ui_session_name(ui)
    if session:
        # The stable key, not the display name: a conversation is renamed after
        # its first message, and the first turn's row keeps the earlier name.
        return _Window(session_key=get_conversation_key(session)), f"session {session}"
    # A headless run records no session name, so "this session" would select
    # nothing; the day is the smallest window that still means something.
    return _Window(since=_get_local_midnight(now)), "today (no session name)"


def _get_local_midnight(now: datetime) -> datetime:
    """Local midnight: the user's day, not UTC's."""
    local = now.astimezone()
    return local.replace(hour=0, minute=0, second=0, microsecond=0)
