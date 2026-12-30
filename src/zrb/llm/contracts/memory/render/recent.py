"""`## Recent`: the year and week, the handover, the day, then the log.

The order is also the eviction order. A cap cuts the tail, and the tail has to be
the least useful line, so the log runs newest first: dropping the oldest line of
a capped block loses a memory nobody would have read.
"""

from __future__ import annotations

from collections.abc import Sequence

from zrb.llm.contracts.memory.model import GLOBAL_SCOPE, Diary, WeekNote, YearNote
from zrb.llm.contracts.memory.render.layout import RECENT_HEADING
from zrb.llm.contracts.memory.render.text import (
    is_injectable_memory_text,
    normalize_one_line,
    render_section,
)


def render_recent(
    handover: Diary | None,
    today_entry: Diary | None,
    log_tail: Sequence[str],
    *,
    previous_entry: Diary | None = None,
    week_note: WeekNote | None = None,
    year_note: YearNote | None = None,
    handover_scope: str = GLOBAL_SCOPE,
    handover_text: str | None = None,
    v1_layout: bool = False,
) -> str:
    """`## Recent`: year/week, scoped handover, today, last day, then the log."""
    today_id = today_entry.id if today_entry is not None else ""
    handover_id = handover.id if handover is not None else ""
    dated = [
        year_note_line(year_note),
        week_note_line(week_note, v1_layout=v1_layout),
        _handover_line(
            handover,
            today_entry,
            handover_scope,
            handover_text,
            v1_layout=v1_layout,
        ),
        _today_line(today_entry, v1_layout=v1_layout),
        _previous_line(previous_entry, today_id, handover_id, v1_layout=v1_layout),
    ]
    lines = [line for line in dated if line]
    lines.extend(
        line
        for line in reversed(list(log_tail))
        if line.strip() and is_injectable_memory_text(line)
    )
    if not lines:
        return ""
    return render_section(RECENT_HEADING, lines)


def week_note_line(note: WeekNote | None, *, v1_layout: bool = False) -> str:
    """The week's frame as one line, or ``""`` when there is no note."""
    if note is None or not is_injectable_memory_text(note.claim):
        return ""
    prefix = "week" if v1_layout else "journal/weeks"
    return (
        f"- Week ({note.id}): {normalize_one_line(note.claim)} [{prefix}/{note.id}.md]"
    )


def year_note_line(note: YearNote | None) -> str:
    """The year's frame as one line, or ``""`` when there is no note."""
    if note is None or not is_injectable_memory_text(note.claim):
        return ""
    return f"- Year ({note.id}): {normalize_one_line(note.claim)} [journal/years/{note.id}.md]"


def _handover_line(
    handover: Diary | None,
    today_entry: Diary | None,
    handover_scope: str = GLOBAL_SCOPE,
    handover_text: str | None = None,
    *,
    v1_layout: bool = False,
) -> str:
    """The newest state of play, dated unless it is the same day as `Today`."""
    if handover is None or not handover.is_active:
        return ""
    text = handover_text if handover_text is not None else handover.handover
    if not text.strip() or not is_injectable_memory_text(text):
        return ""
    same_day = today_entry is not None and handover.id == today_entry.id
    scope_tag = (
        f", scope:{handover_scope}"
        if handover_scope and handover_scope != GLOBAL_SCOPE
        else ""
    )
    if same_day:
        label = f"- Handover ({scope_tag[2:]})" + ":" if scope_tag else "- Handover:"
    else:
        label = f"- Handover ({handover.id}{scope_tag}):"
    reference = "" if same_day else _diary_reference(handover, v1_layout=v1_layout)
    return f"{label} {normalize_one_line(text)}{reference}"


def _today_line(today_entry: Diary | None, *, v1_layout: bool = False) -> str:
    """The day as it stands, unless the store has retired it.

    A retired day stays on disk with its claim untouched, so the injection check
    alone cannot keep it out of the block a moment after `forget` takes it out:
    the tools say the day was forgotten and the next prompt would say it again.
    """
    if (
        today_entry is None
        or not today_entry.is_active
        or not is_injectable_memory_text(today_entry.claim)
    ):
        return ""
    return (
        f"- Today ({today_entry.id}): {normalize_one_line(today_entry.claim)}"
        f"{_diary_reference(today_entry, v1_layout=v1_layout)}"
    )


def _previous_line(
    previous_entry: Diary | None,
    today_id: str,
    handover_id: str,
    *,
    v1_layout: bool = False,
) -> str:
    """The last day written, dated. A day is never its own previous day.

    One day can be both the newest state of play and the last day written, and
    its file is named once: a second reference to the same file says nothing the
    first did not. A retired day is not the last day written — it is a page the
    user took back, and naming it here would put it in front of a model that has
    no reason to trust it.
    """
    if (
        previous_entry is None
        or previous_entry.id == today_id
        or not previous_entry.is_active
        or not is_injectable_memory_text(previous_entry.claim)
    ):
        return ""
    reference = (
        ""
        if previous_entry.id == handover_id
        else _diary_reference(previous_entry, v1_layout=v1_layout)
    )
    return (
        f"- {previous_entry.id}: {normalize_one_line(previous_entry.claim)}{reference}"
    )


def _diary_reference(entry: Diary, *, v1_layout: bool = False) -> str:
    """The file that holds the day, and how large a body it holds.

    Neither a body nor the whole of a day is injected — the block is capped and
    a day is a page — so the path is what lets a later session read the day
    rather than the claim. Its size is what says whether reading it is worth the
    tokens, and a day written without a body names the file alone.
    """
    prefix = "diary" if v1_layout else "journal/days"
    size = len(entry.body.strip())
    if size == 0:
        return f" [{prefix}/{entry.id}.md]"
    return f" [{prefix}/{entry.id}.md, body {size} chars]"
