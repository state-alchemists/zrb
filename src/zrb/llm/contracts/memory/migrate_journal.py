"""The journal's activity-log day files: log lines and handovers."""

from __future__ import annotations

import os
import re
from collections.abc import Iterator
from datetime import date

from zrb.config.config import CFG
from zrb.llm.contracts.memory import paths, store
from zrb.llm.contracts.memory.migrate_text import (
    WITHHELD_CLAIM,
    WITHHELD_HANDOVER,
    cut_at_word,
    first_sentence,
)
from zrb.llm.contracts.memory.model import MAX_CLAIM_CHARS, Diary, injection_reason

_LOG_LINE = re.compile(r"^- (\d{2}:\d{2}) — (.*)$")
_PROJECT = re.compile(r"·\s*project:\s*([A-Za-z0-9_.-]+)")
# The journal's own line metadata: a file list and an importance rank. Both are
# about the journal, not about what happened.
_FILES_METADATA = re.compile(r"\s+(?:·\s*)?Files:\s*.*?(?=·|$)")
_IMPORTANCE = re.compile(r"·\s*imp\s*\d+\.?\s*$")


def migrate_log(source: str, dry_run: bool, unreadable: set[str]) -> dict[str, int]:
    """Every activity line, one log file per day."""
    written = {"log_lines": 0}
    for day, text in _read_day_files(source, unreadable):
        lines = [line for line in text.splitlines() if _LOG_LINE.match(line)]
        if not lines:
            continue
        written["log_lines"] += (
            len(_create_entry_lines(day, lines))
            if dry_run
            else _write_log(day, lines, unreadable)
        )
    return written


def migrate_handovers(
    source: str, dry_run: bool, unreadable: set[str]
) -> dict[str, int]:
    """A day file's handover paragraph, as that day's diary entry."""
    written = {"diary": 0}
    for day, text in _read_day_files(source, unreadable):
        handover = _handover_of(text)
        if not handover:
            continue
        # The day may already have an entry, written by a session. Its claim
        # and body are newer than the journal's handover, so it is kept.
        if store.load_diary(day) is not None:
            continue
        handover, claim = _handover_and_claim(handover)
        if not claim:
            continue
        if not dry_run:
            store.save_diary(
                Diary(
                    id=day,
                    claim=claim,
                    handover=handover,
                    source="migrated",
                    updated=store.now(),
                )
            )
        written["diary"] += 1
    return written


def _read_day_files(source: str, unreadable: set[str]) -> Iterator[tuple[str, str]]:
    """Each readable day file as `(day, text)`; an unreadable one is added to *unreadable*."""
    root = os.path.join(source, "activity-log")
    for directory, _subdirs, names in os.walk(root):
        for name in names:
            day = name.removesuffix(".md")
            if name == "index.md" or not _is_date(day):
                continue
            path = os.path.join(directory, name)
            text = store.read_document_strict(path)
            if text is None:
                unreadable.add(path)
                continue
            yield day, text


def _handover_and_claim(handover: str) -> tuple[str, str]:
    """The handover to store and its claim, both stand-ins when the text reads as an instruction."""
    limit = CFG.LLM_MEMORY_HANDOVER_MAX_CHARS
    handover = cut_at_word(handover, limit)
    if injection_reason(handover):
        # The notice stands in for text that could not be kept. It is cut
        # like any other handover, so no stored handover outgrows the cap.
        return cut_at_word(WITHHELD_HANDOVER, limit), WITHHELD_CLAIM
    return handover, cut_at_word(first_sentence(handover), MAX_CLAIM_CHARS)


def _create_entry_lines(day: str, lines: list[str]) -> list[str]:
    """The journal lines this day's log does not already hold, normalised."""
    seen = set(store.log_lines(day))
    fresh: list[str] = []
    for line in lines:
        normalised = _normalise_log_line(line)
        if normalised in seen:
            continue
        seen.add(normalised)
        fresh.append(normalised)
    return fresh


def _write_log(day: str, lines: list[str], unreadable: set[str]) -> int:
    """Merge the journal's lines into the day's log; return how many are new.

    The reviewer writes events into the same files. A migration that rewrote a
    day would delete everything the memory system had already logged for it, so
    the day is read first and only lines it does not already hold are added — and
    only those are counted, because a second run changes nothing.

    That read is the store's strict one: `log_lines` reports a day it could not
    read as empty, and this merge would then write the journal's lines over it.
    Such a day is reported beside the files the pass could not read, and keeps
    the bytes it has.
    """
    path = paths.log_path(day)
    try:
        store.read_log_day(path)
    except store.UnreadableLogDay:
        unreadable.add(path)
        return 0
    fresh = _create_entry_lines(day, lines)
    if not fresh:
        return 0
    merged = sorted(store.log_lines(day) + fresh, key=_clock_key)
    content = "\n".join([f"# {day}", *merged])
    store.write_document(path, content + "\n")
    return len(fresh)


def _clock_key(line: str) -> tuple[int, int]:
    """Sort a log line by its clock time; an unstamped line goes last.

    A stable sort keeps the file's own order within one minute, so a re-run does
    not reshuffle what an earlier run wrote.
    """
    match = _LOG_LINE.match(line)
    if match is None:
        return (99, 99)
    hours, minutes = match.group(1).split(":")
    return (int(hours), int(minutes))


def _normalise_log_line(line: str) -> str:
    """`- HH:MM — text (project)`: the metadata the journal grew, dropped."""
    match = _LOG_LINE.match(line)
    if match is None:
        return line
    stamp, text = match.groups()
    project = _PROJECT.search(text)
    text = _FILES_METADATA.sub("", text)
    if project:
        text = _PROJECT.sub("", text)
    text = _IMPORTANCE.sub("", text)
    text = " ".join(text.split()).rstrip(".")
    if project:
        return f"- {stamp} — {text}. ({project.group(1)})"
    return f"- {stamp} — {text}."


def _handover_of(text: str) -> str:
    """The day's handover: its `## Handover` section, else prose after the log.

    The heading comes first because a day file's handover sits under one and is
    followed by derived sections (`## Backlinks`), so "everything after the last
    log line" would swallow the backlinks into the state of play.
    """
    lines = text.splitlines()
    for position, line in enumerate(lines):
        if line.strip().lower() == "## handover":
            return _prose_until_heading(lines[position + 1 :])
    return _prose_until_heading(lines[_after_last_log_line(lines) :])


def _after_last_log_line(lines: list[str]) -> int:
    start = 0
    for position, line in enumerate(lines):
        if _LOG_LINE.match(line):
            start = position + 1
    return start


def _prose_until_heading(lines: list[str]) -> str:
    kept: list[str] = []
    for line in lines:
        if line.startswith("## "):
            break
        kept.append(line)
    return " ".join(" ".join(kept).split())


def _is_date(value: str) -> bool:
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return True
