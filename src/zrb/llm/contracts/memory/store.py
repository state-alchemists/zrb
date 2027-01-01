"""Reading and writing the store.

Every write runs in one transaction: take the lock, then read, then merge, then
render, then write, then commit. The order is the point: reading before taking
the lock lets two sessions revising one subject each read the old claim, and the
second silently drops the first's revision. One memory directory is shared by
every session, worktree and install on a machine, so that is the normal case
rather than a corner.

A read needs no lock: files are replaced atomically, so a reader sees the old
document or the new one and never half of either.
"""

from __future__ import annotations

import copy
import os
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date, datetime, timedelta

from zrb.config.config import CFG
from zrb.llm.contracts.memory import paths
from zrb.llm.contracts.memory.audit_trail import git_commit  # noqa: F401
from zrb.llm.contracts.memory.fact_cache import FactCache
from zrb.llm.contracts.memory.model import (
    Diary,
    Fact,
    WeekNote,
    YearNote,
    date_error,
    format_stamp,
    id_error,
    week_error,
    week_span,
    year_error,
)
from zrb.llm.contracts.memory.scope import (
    GLOBAL_SCOPE,
    extract_log_line_scope,
    is_scope_inherited,
    normalize_scope,
    resolve_active_scope,
)
from zrb.util.contextvar_scope import scoped
from zrb.util.file_lock import hold_file_lock
from zrb.util.owner_only import makedirs_owner_only, write_text_owner_only

# The handover a first turn reads is the newest one, but only while it is recent:
# a two-month-old "ask for the DNS credentials" is a thread that ended.
_HANDOVER_MAX_AGE_DAYS = 7

# A week note is written for a week that has finished, so the one the block shows
# on Monday is a day old. It stays the week's frame for a fortnight: after that
# either a newer week has replaced it, or nothing was written and a month-old
# summary would be a claim about a different month.
_WEEK_NOTE_MAX_AGE_DAYS = 14

_TIME_FORMAT = "%H:%M"


# The day a memory review is dated by, while one runs (`as_of`). Empty outside.
_as_of_day: ContextVar[str] = ContextVar("memory_as_of_day", default="")


def today() -> str:
    """Today's date, or the day of the turn under review inside `as_of`."""
    return _as_of_day.get() or date.today().isoformat()


@contextmanager
def as_of(day: str) -> Iterator[None]:
    """Read *day* as today for the block: a review is dated by its turn, not its run.

    A review replayed the next morning, or one that runs past midnight, still
    writes a retirement, a loop's age and a log line under the day the turn
    ended. A blank *day* (a turn with no end time) leaves the clock as it is.
    The value is a context variable, so the reviewer's own tool calls, which run
    in tasks and threads copied from it, read the same day.
    """
    with scoped(_as_of_day, day):
        yield


def now() -> str:
    return format_stamp()


def read_document_strict(path: str) -> str | None:
    """The file's text, or ``None`` when it cannot be read.

    A migration must tell an empty note from an unreadable one: it may not mark
    the notes directory converted while a note is still unread, or that note is
    never retried. Everything else wants `read_document`, which degrades an
    unreadable file to "absent" so a turn never fails over it.
    """
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except (OSError, UnicodeError):
        return None


def read_document(path: str) -> str:
    """The file's text, or ``""`` when it cannot be read.

    Invalid UTF-8 counts as unreadable: a store is browsable and syncable, so a
    corrupted or wrongly-encoded file must degrade to "absent" rather than take a
    turn down through `render_memory_block` or a search.
    """
    text = read_document_strict(path)
    return "" if text is None else text


class UnreadableLogDay(OSError):
    """A log day that cannot be read, so the append that needed it was refused.

    It is an `OSError` because its callers already answer one that way: a log
    line that could not be written is a missing line, never a failed turn.
    """


def read_log_day(path: str) -> str:
    """The day's whole text for a read-modify-write, or `UnreadableLogDay`.

    `read_document` degrades an unreadable file to "absent" so no reader fails
    over it, which a writer cannot afford: it would then write the day back from
    nothing, and everything the day held would be gone. A day that does not exist
    yet is empty — the one case a writer may take for a file to start.
    """
    text = read_document_strict(path)
    if text is not None:
        return text
    if not os.path.exists(path):
        return ""
    raise UnreadableLogDay(
        f"{path} could not be read, so the append was refused and the day keeps "
        "the bytes it already had. Fix or move that file, and the next event "
        "appends to a day that can be read."
    )


def write_document(path: str, content: str) -> None:
    """Write *content* to *path* atomically, owner-only.

    The temporary file sits beside the target so `os.replace` is a rename on one
    filesystem: a reader never sees a document that is still being written, which
    is what lets `search` run without the lock.
    """
    directory = os.path.dirname(path)
    makedirs_owner_only(directory)
    temporary = os.path.join(directory, f".{os.path.basename(path)}.tmp")
    write_text_owner_only(temporary, content)
    os.replace(temporary, path)


@contextmanager
def locked(*, migrate: bool = True) -> Iterator[None]:
    """Hold the store's write lock. Taken *before* the read, always.

    When a pending ``memory-v1 -> memory-v2`` migration has not completed yet
    (for example because an earlier read timed out waiting for the lock), the
    migration runs under this lock before yielding so no normal v2 write can
    shadow an unmigrated v1 entry.
    """
    paths.ensure_store()
    with hold_file_lock(paths.lock_path(), timeout=CFG.LLM_MEMORY_LOCK_TIMEOUT):
        if migrate and paths.should_convert_v2():
            paths.convert_v2_locked()
        yield


def load_fact(fact_id: str, include_retired: bool = True) -> Fact | None:
    """The fact under *fact_id*, or ``None``.

    A retired fact is returned by default: `forget` keeps the file, and a caller
    that must not revive or re-render it filters on `active` itself. A name the
    store could not have written reads as an empty read rather than an error: a
    reader is never the place a bad name should surface.
    """
    if not fact_id:
        return None
    try:
        fact = Fact.from_markdown(read_document(paths.fact_path(fact_id)))
    except ValueError:
        return None
    if fact is None:
        return None
    # The file name is the id. A document whose frontmatter disagrees is not the
    # fact that was asked for, and retiring it would write a different subject.
    if fact.id != fact_id:
        return None
    if not include_retired and not fact.is_active:
        return None
    return fact


def save_fact(fact: Fact) -> None:
    write_document(paths.fact_path(fact.id), fact.to_markdown())


def load_facts(
    include_retired: bool = False, include_bodies: bool = True
) -> list[Fact]:
    """Every fact, ordered by id, so a rendered core is the same bytes twice.

    Each is a copy of the parse `FactCache` keeps, so a caller that edits one
    edits its own. Callers that only read frontmatter (such as per-prompt recall)
    pass ``include_bodies=False`` so cold reads can be served from the disposable
    ``.state/entries-meta.json`` cache without opening every file's body.
    """
    _directory, _version, facts = load_facts_snapshot(
        include_retired=include_retired, include_bodies=include_bodies
    )
    return facts


def load_facts_snapshot(
    include_retired: bool = False, include_bodies: bool = True
) -> tuple[str, int, list[Fact]]:
    """``(facts_dir, version, facts)`` for callers that cache derived indexes."""
    directory = paths.facts_dir()
    try:
        version, parsed = _fact_cache.read(
            directory, parse=_parse_fact_file, include_bodies=include_bodies
        )
    except OSError:
        return directory, 0, []
    # Shallow is whole: every field is a string, a bool or a tuple.
    filtered = [copy.copy(fact) for fact in parsed if include_retired or fact.is_active]
    return directory, version, filtered


def load_scoped_facts(
    active_scope: str | None = None,
    *,
    include_retired: bool = False,
    include_bodies: bool = True,
) -> list[Fact]:
    """Facts visible to *active_scope* (defaulting to the resolved session scope)."""
    scope = resolve_active_scope() if active_scope is None else active_scope
    return [
        fact
        for fact in load_facts(
            include_retired=include_retired, include_bodies=include_bodies
        )
        if is_scope_inherited(fact.scope, scope)
    ]


def _parse_fact_file(path: str, name: str) -> Fact | None:
    """The fact *path* holds, or ``None`` when it is not one this store wrote."""
    fact = Fact.from_markdown(read_document(path))
    # The file name *is* the id, and an id that is not a subject id was not
    # written by this store. A mismatch is skipped rather than reported: a
    # pointer that names a file the store does not hold is worse than no
    # pointer, because the reader believes it.
    if fact is None or id_error(fact.id) is not None:
        return None
    if name.removesuffix(".md") != fact.id:
        return None
    return fact


_fact_cache = FactCache()


def load_diary(day: str, include_retired: bool = True) -> Diary | None:
    """The day's entry, or ``None``.

    A retired day is returned by default, like `load_fact`: `forget` keeps the
    file, and the delta is a caller that must see it in order to report the
    forget. A caller that renders — the block — asks for an active day and
    filters here, because reading a retired one back would undo the forget in
    the very prompt that is meant to stop relying on it.
    """
    try:
        entry = Diary.from_markdown(read_document(paths.diary_path(day)))
    except ValueError:
        return None
    if entry is None or entry.id != day:
        return None
    if not include_retired and not entry.is_active:
        return None
    return entry


def save_diary(entry: Diary) -> None:
    write_document(paths.diary_path(entry.id), entry.to_markdown())


def load_diaries(include_retired: bool = False) -> dict[str, Diary]:
    """Every diary entry keyed by its date, newest first."""
    entries: dict[str, Diary] = {}
    directory = paths.diary_dir()
    try:
        names = sorted(os.listdir(directory), reverse=True)
    except OSError:
        return entries
    for name in names:
        if not name.endswith(".md") or name.startswith("."):
            continue
        entry = Diary.from_markdown(read_document(os.path.join(directory, name)))
        if entry is None or date_error(entry.id) is not None:
            continue
        if name.removesuffix(".md") != entry.id:
            continue
        if not include_retired and not entry.is_active:
            continue
        entries[entry.id] = entry
    return entries


def load_week(week: str) -> WeekNote | None:
    try:
        note = WeekNote.from_markdown(read_document(paths.week_path(week)))
    except ValueError:
        return None
    if note is None or note.id != week:
        return None
    return note


def save_week(note: WeekNote) -> None:
    write_document(paths.week_path(note.id), note.to_markdown())


def load_weeks() -> dict[str, WeekNote]:
    """Every active week note, keyed by its ISO week, newest first.

    An ISO week id is zero-padded and a year's weeks sort inside the year, so
    filename order is chronological order — no date parsing is needed to sort.
    """
    notes: dict[str, WeekNote] = {}
    try:
        names = sorted(os.listdir(paths.week_dir()), reverse=True)
    except OSError:
        return notes
    for name in names:
        if not name.endswith(".md") or name.startswith("."):
            continue
        path = os.path.join(paths.week_dir(), name)
        note = WeekNote.from_markdown(read_document(path))
        if note is None or not note.is_active:
            continue
        if name.removesuffix(".md") != note.id:
            continue
        # A week the calendar does not have — `2026-W54`, a hand-edit that meant
        # `W45` — is absent rather than fatal: `week_span` below would raise, and
        # a store that cannot be read because one file is wrong is worse than a
        # store missing one file.
        if week_error(note.id) is not None:
            continue
        notes[note.id] = note
    return notes


def latest_week_note(today_day: str | None = None) -> WeekNote | None:
    """The newest week note still worth showing, or ``None``.

    Only a finished week is a note: the week being lived through has its days,
    and a summary of four of them would be rewritten before it was read. The
    first note that is old enough to be stale ends the search, because the rest
    are older still.
    """
    current = _as_date(today_day) or date.today()
    for week, note in load_weeks().items():
        _, sunday = week_span(week)
        ended = _as_date(sunday)
        if ended is None or ended > current:
            continue
        if (current - ended).days > _WEEK_NOTE_MAX_AGE_DAYS:
            return None
        return note
    return None


def load_year(year: str) -> YearNote | None:
    try:
        note = YearNote.from_markdown(read_document(paths.year_path(year)))
    except ValueError:
        return None
    if note is None or note.id != year:
        return None
    return note


def save_year(note: YearNote) -> None:
    write_document(paths.year_path(note.id), note.to_markdown())


def load_years() -> dict[str, YearNote]:
    """Every active year note, keyed by ``YYYY``, newest first."""
    notes: dict[str, YearNote] = {}
    try:
        names = sorted(os.listdir(paths.year_dir()), reverse=True)
    except OSError:
        return notes
    for name in names:
        if not name.endswith(".md") or name.startswith("."):
            continue
        note = YearNote.from_markdown(
            read_document(os.path.join(paths.year_dir(), name))
        )
        if note is None or not note.is_active:
            continue
        if name.removesuffix(".md") != note.id or year_error(note.id) is not None:
            continue
        notes[note.id] = note
    return notes


def latest_year_note(today_day: str | None = None) -> YearNote | None:
    """The newest finished calendar year note, or ``None``."""
    current_year = (today_day or today())[:4]
    for year_id, note in load_years().items():
        if year_id < current_year:
            return note
    return None


def latest_handover(today_day: str | None = None) -> Diary | None:
    """The newest entry carrying a handover, within the last week."""
    current = _as_date(today_day) or date.today()
    oldest = current - timedelta(days=_HANDOVER_MAX_AGE_DAYS)
    for day, entry in load_diaries().items():
        when = _as_date(day)
        if when is None or when < oldest or when > current:
            continue
        if entry.handover.strip():
            return entry
    return None


def latest_scoped_handover(
    today_day: str | None = None, active_scope: str = GLOBAL_SCOPE
) -> tuple[Diary | None, str, str]:
    """Return ``(diary, matched_scope, text)`` for *active_scope*, within a week.

    When running in a project scope (``active_scope != '*'``), prefers the most
    recent inherited non-global handover within the window before falling back
    to a global handover.
    """
    current = _as_date(today_day) or date.today()
    oldest = current - timedelta(days=_HANDOVER_MAX_AGE_DAYS)
    scope = normalize_scope(active_scope)
    global_fallback: tuple[Diary, str, str] | None = None
    for day, entry in load_diaries().items():
        when = _as_date(day)
        if when is None or when < oldest or when > current:
            continue
        matched_scope, text = entry.handover_for_scope(scope)
        if not text:
            continue
        if scope == GLOBAL_SCOPE or matched_scope != GLOBAL_SCOPE:
            return entry, matched_scope, text
        if global_fallback is None:
            global_fallback = (entry, matched_scope, text)
    if global_fallback is not None:
        return global_fallback
    return None, "", ""


def latest_diary_before(day: str) -> Diary | None:
    """The newest active entry strictly before *day*, or ``None``.

    `load_diaries` is newest first and a day is its id, so the first entry that
    sorts earlier is the one wanted. Left unbounded on purpose: a store written
    to last month still has a last day, and the line carries its date, so naming
    an old one is honest where naming none would be silent.
    """
    for entry_day, entry in load_diaries().items():
        if entry_day < day:
            return entry
    return None


def log_lines(day: str) -> list[str]:
    """The event lines of *day*: the `# date` header is not one of them."""
    return [
        line
        for line in read_document(paths.log_path(day)).splitlines()
        if line.strip() and not line.startswith("# ")
    ]


def append_log(
    text: str,
    tags: str = "",
    day: str | None = None,
    *,
    scope: str | None = None,
) -> str:
    """Append one line to today's log and return the line as written.

    The date is the filename and the clock time is derived, so a day file cannot
    hold a line from another day and the writer never supplies either.

    A day file is one line per event, with the day's header on the first line and
    no blank line between any two. Joining whole lines is what keeps that true:
    the file already ends with a newline, so writing one before the event would
    leave a gap under every appended line. A blank line an older writer or a
    hand edit left is dropped on the way out, so an old day heals as it grows.

    The read is strict, because this write returns the whole day: a day the store
    could not read is refused and left as it was, where `read_document`'s empty
    answer would have written the new line over it. See `read_log_day`.
    """
    entry_day = day or today()
    body = " ".join(text.split())
    stamp = datetime.now().strftime(_TIME_FORMAT)
    tag_parts = [part.strip() for part in tags.split(",") if part.strip()]
    if scope is not None:
        norm_scope = normalize_scope(scope)
        if norm_scope != GLOBAL_SCOPE and f"scope:{norm_scope}" not in tag_parts:
            tag_parts.append(f"scope:{norm_scope}")
    suffix = f" ({', '.join(tag_parts)})" if tag_parts else ""
    line = f"- {stamp} — {body}{suffix}"
    path = paths.log_path(entry_day)
    kept = [old for old in read_log_day(path).splitlines() if old.strip()]
    if not kept:
        kept = [f"# {entry_day}"]
    write_document(path, "\n".join([*kept, line]) + "\n")
    return line


def recent_log_lines(
    limit: int = 4,
    day: str | None = None,
    *,
    active_scope: str | None = None,
) -> list[str]:
    """The last *limit* lines, today's first and yesterday's when today is short."""
    if limit <= 0:
        return []
    current = _as_date(day) or date.today()
    lines: list[str] = []
    for offset in (0, 1):
        wanted_day = current - timedelta(days=offset)
        wanted = wanted_day.isoformat()
        # A line lifted from another day carries the date it came from; a line
        # from today does not, because "today" is already the block's heading.
        prefix = (
            "" if offset == 0 else f"- {wanted_day.month:02d}-{wanted_day.day:02d} "
        )
        day_lines = [
            line
            for line in log_lines(wanted)
            if active_scope is None
            or is_scope_inherited(extract_log_line_scope(line), active_scope)
        ]
        if offset:
            day_lines = [f"{prefix}{line.removeprefix('- ')}" for line in day_lines]
        lines = day_lines + lines
        if len(lines) >= limit:
            break
    return lines[-limit:]


def _as_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None
