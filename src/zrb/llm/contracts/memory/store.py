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
import json
import os
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date, datetime, timedelta

from zrb.config.config import CFG
from zrb.llm.contracts.memory import paths
from zrb.llm.contracts.memory.audit_trail import git_commit  # noqa: F401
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
from zrb.llm.contracts.memory.receipt import SessionReceipt
from zrb.llm.contracts.memory.scope import (
    GLOBAL_SCOPE,
    extract_log_line_scope,
    is_scope_inherited,
    normalize_scope,
    resolve_active_scope,
)
from zrb.util.contextvar_scope import scoped
from zrb.util.file_lock import FileLockTimeout, hold_file_lock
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

    Each is a copy of the parse `_FactCache` keeps, so a caller that edits one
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
        version, parsed = _fact_cache.read(directory, include_bodies=include_bodies)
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


# What identifies one version of a fact file: a replace gives it a new inode, an
# edit in place a new modification time or size.
_FileStamp = tuple[int, int, int]
_META_CACHE_FILENAME = "entries-meta.json"
_META_CACHE_SCHEMA = 2
_meta_cache_write_lock = threading.Lock()


class _FactCache:
    """The parsed facts of one directory, re-read only where a file changed.

    A turn reads the whole store three or four times (the recall hook twice, the
    memory block once more), and a store of thousands of notes takes most of a
    second to read and parse each time. A `stat` per file is what tells a changed
    note from an unchanged one, so a note written by another session, or edited
    by hand, is read again on the next call and an unchanged one never is.

    Frontmatter metadata is also persisted to the disposable, gitignored
    ``.state/entries-meta.json`` cache so a fresh process can answer subject-only
    reads (`include_bodies=False`) without opening unchanged files.

    Only the last directory is kept: a process reads one store, and a test that
    points at another one replaces it rather than growing beside it.
    """

    def __init__(self) -> None:
        self._directory = ""
        self._version = 0
        # name -> (stamp, parsed Fact or None, has_body)
        self._entries: dict[str, tuple[_FileStamp, Fact | None, bool]] = {}
        self._lock = threading.Lock()

    def read(
        self, directory: str, *, include_bodies: bool = True
    ) -> tuple[int, list[Fact]]:
        """``(version, facts)`` in *directory*, ordered by id, or `OSError`."""
        files = _scan_fact_files(directory)
        with self._lock:
            is_same_dir = self._directory == directory
            known = self._entries if is_same_dir else {}
        if not is_same_dir:
            known = _read_meta_cache(directory)
        entries, dirty = _refresh_entries(files, known, include_bodies=include_bodies)
        with self._lock:
            if self._directory == directory:
                merged = _merge_cache_entries(self._entries, entries)
                changed = dirty or _has_entry_set_changed(self._entries, merged)
            else:
                merged = entries
                changed = True
            if changed:
                self._version += 1
            self._directory, self._entries = directory, merged
            version = self._version
        if dirty or _has_entry_set_changed(known, merged):
            _write_meta_cache(directory, merged)
        facts = [fact for _, fact, _ in merged.values() if fact is not None]
        facts.sort(key=lambda item: item.id)
        return version, facts


def _merge_cache_entries(
    current: dict[str, tuple[_FileStamp, Fact | None, bool]],
    incoming: dict[str, tuple[_FileStamp, Fact | None, bool]],
) -> dict[str, tuple[_FileStamp, Fact | None, bool]]:
    """Keep already-loaded bodies when a bodyless refresh sees the same stamp."""
    merged: dict[str, tuple[_FileStamp, Fact | None, bool]] = {}
    for name, item in incoming.items():
        stamp, _fact, has_body = item
        existing = current.get(name)
        if (
            not has_body
            and existing is not None
            and existing[0] == stamp
            and existing[2]
        ):
            merged[name] = existing
        else:
            merged[name] = item
    return merged


def _scan_fact_files(directory: str) -> list[os.DirEntry[str]]:
    with os.scandir(directory) as scan:
        return [
            entry
            for entry in scan
            if entry.name.endswith(".md") and not entry.name.startswith(".")
        ]


def _has_entry_set_changed(
    known: dict[str, tuple[_FileStamp, Fact | None, bool]],
    entries: dict[str, tuple[_FileStamp, Fact | None, bool]],
) -> bool:
    return len(entries) != len(known) or set(entries) != set(known)


def _refresh_entries(
    files: list[os.DirEntry[str]],
    known: dict[str, tuple[_FileStamp, Fact | None, bool]],
    *,
    include_bodies: bool,
) -> tuple[dict[str, tuple[_FileStamp, Fact | None, bool]], bool]:
    entries: dict[str, tuple[_FileStamp, Fact | None, bool]] = {}
    dirty = False
    for entry in files:
        stamp = _stamp(entry)
        if stamp is None:
            continue
        cached = known.get(entry.name)
        if (
            cached is not None
            and cached[0] == stamp
            and (not include_bodies or cached[2])
        ):
            entries[entry.name] = cached
            continue
        # `_parse_fact_file` always parses the full document including `body`.
        entries[entry.name] = (stamp, _parse_fact_file(entry.path, entry.name), True)
        dirty = True
    return entries, dirty


def _meta_cache_path(facts_directory: str) -> str:
    store_root = os.path.dirname(facts_directory)
    return os.path.join(store_root, paths.STATE_DIR, _META_CACHE_FILENAME)


def _read_meta_cache(
    facts_directory: str,
) -> dict[str, tuple[_FileStamp, Fact | None, bool]]:
    """Read disposable frontmatter cache, returning empty dict on any error."""
    path = _meta_cache_path(facts_directory)
    try:
        with open(path, encoding="utf-8") as f:
            payload = json.load(f)
    except (OSError, ValueError):
        return {}
    if not isinstance(payload, dict) or payload.get("schema") != _META_CACHE_SCHEMA:
        return {}
    raw_entries = payload.get("entries")
    if not isinstance(raw_entries, dict):
        return {}
    loaded: dict[str, tuple[_FileStamp, Fact | None, bool]] = {}
    for name, item in raw_entries.items():
        parsed = _decode_meta_entry(item)
        if parsed is not None:
            loaded[str(name)] = parsed
    return loaded


def _decode_meta_entry(
    item: object,
) -> tuple[_FileStamp, Fact | None, bool] | None:
    if not isinstance(item, dict):
        return None
    stamp = _decode_stamp(item.get("stamp"))
    if stamp is None:
        return None
    fields = item.get("fact")
    if fields is None:
        return (stamp, None, False)
    fact = _decode_fact_fields(fields)
    return (stamp, fact, False) if fact is not None else None


def _decode_stamp(raw: object) -> _FileStamp | None:
    if not isinstance(raw, list) or len(raw) != 3:
        return None
    if not all(isinstance(v, int) and not isinstance(v, bool) for v in raw):
        return None
    return (raw[0], raw[1], raw[2])


def _decode_fact_fields(fields: object) -> Fact | None:
    if not isinstance(fields, dict):
        return None
    fact_id = fields.get("id")
    claim = fields.get("claim")
    if not isinstance(fact_id, str) or not isinstance(claim, str):
        return None
    fact_id, claim = fact_id.strip(), claim.strip()
    if not fact_id or not claim or id_error(fact_id) is not None:
        return None
    tags = _decode_str_tuple(fields.get("tags", ()))
    cues = _decode_str_tuple(fields.get("cues", ()))
    when = _decode_str_tuple(fields.get("when", ()))
    if tags is None or cues is None or when is None:
        return None
    return Fact(
        id=fact_id,
        claim=claim,
        kind=str(fields.get("kind", "fact")),
        scope=normalize_scope(str(fields.get("scope", GLOBAL_SCOPE))),
        status=str(fields.get("status", "active")),
        pin=bool(fields.get("pin", False)),
        tags=tags,
        cues=cues,
        closed_set=bool(fields.get("closed_set", False)),
        applies_when=str(fields.get("applies_when", "")),
        when=when,
        until=str(fields.get("until", "")),
        evidence=str(fields.get("evidence", "")),
        source=str(fields.get("source", "")),
        updated=str(fields.get("updated", "")),
        reason=str(fields.get("reason", "")),
        retired_on=str(fields.get("retired_on", "")),
        retired_by=str(fields.get("retired_by", "")),
        body="",
    )


def _decode_str_tuple(raw: object) -> tuple[str, ...] | None:
    if not isinstance(raw, (list, tuple)):
        return None
    return tuple(str(item) for item in raw)


def _write_meta_cache(
    facts_directory: str,
    entries: dict[str, tuple[_FileStamp, Fact | None, bool]],
) -> None:
    """Persist frontmatter metadata to `.state/entries-meta.json` (best-effort)."""
    serialized: dict[str, object] = {}
    for name, (stamp, fact, _has_body) in entries.items():
        if fact is None:
            serialized[name] = {"stamp": list(stamp), "fact": None}
            continue
        serialized[name] = {
            "stamp": list(stamp),
            "fact": {
                "id": fact.id,
                "claim": fact.claim,
                "kind": fact.kind,
                "scope": normalize_scope(fact.scope),
                "status": fact.status,
                "pin": fact.pin,
                "tags": list(fact.tags),
                "cues": list(fact.cues),
                "closed_set": fact.closed_set,
                "applies_when": fact.applies_when,
                "when": list(fact.when),
                "until": fact.until,
                "evidence": fact.evidence,
                "source": fact.source,
                "updated": fact.updated,
                "reason": fact.reason,
                "retired_on": fact.retired_on,
                "retired_by": fact.retired_by,
            },
        }
    path = _meta_cache_path(facts_directory)
    payload = json.dumps({"schema": _META_CACHE_SCHEMA, "entries": serialized})
    temporary = os.path.join(
        os.path.dirname(path),
        f".{_META_CACHE_FILENAME}.{os.getpid()}.{threading.get_ident()}.tmp",
    )
    with _meta_cache_write_lock:
        try:
            makedirs_owner_only(os.path.dirname(path))
            write_text_owner_only(temporary, payload)
            os.replace(temporary, path)
        except OSError:
            # Disposable cache: failing to persist never affects correctness.
            try:
                if os.path.exists(temporary):
                    os.remove(temporary)
            except OSError:
                pass


def _stamp(entry: os.DirEntry[str]) -> _FileStamp | None:
    """The file's identity and version, or ``None`` when it vanished meanwhile."""
    try:
        status = entry.stat()
    except OSError:
        return None
    return (status.st_ino, status.st_mtime_ns, status.st_size)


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


_fact_cache = _FactCache()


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


def prune_logs() -> list[str]:
    """Delete log days past `LLM_MEMORY_LOG_RETENTION_DAYS`; return what went.

    Only `log/` is pruned. The diary is what the log was for, so a store that
    kept only the diary is still a store with a past.
    """
    days = CFG.LLM_MEMORY_LOG_RETENTION_DAYS
    if days <= 0:
        return []
    oldest = date.today() - timedelta(days=days)
    removed: list[str] = []
    directory = paths.log_dir()
    try:
        names = sorted(os.listdir(directory))
    except OSError:
        return removed
    for name in names:
        if not name.endswith(".md"):
            continue
        when = _as_date(name.removesuffix(".md"))
        if when is None or when >= oldest:
            continue
        try:
            os.remove(os.path.join(directory, name))
        except OSError:
            continue
        removed.append(name)
    return removed


def prune_receipts(days: int | None = None) -> list[str]:
    """Delete consolidated session receipts older than *days*; return what went.

    *days* defaults to `LLM_MEMORY_RECEIPT_RETENTION_DAYS`, and 0 keeps every
    receipt. Only `journal/sessions/` is pruned, and only a page whose frontmatter
    says `status: consolidated`: a receipt with a turn still waiting for a review
    is the only copy of that turn, so age never removes it. A page that cannot be
    read is left alone — its state is unknown, and the queue refuses it too.
    """
    if days is None:
        days = CFG.LLM_MEMORY_RECEIPT_RETENTION_DAYS
    if days <= 0:
        return []
    oldest = date.today() - timedelta(days=days)
    removed: list[str] = []
    directory = paths.sessions_dir()
    if not os.path.isdir(directory):
        return removed
    try:
        with locked():
            removed = _prune_receipts_locked(directory, oldest)
    except (FileLockTimeout, OSError):
        return []
    return removed


def _prune_receipts_locked(directory: str, oldest: date) -> list[str]:
    try:
        names = sorted(os.listdir(directory))
    except OSError:
        return []
    removed: list[str] = []
    for name in names:
        if not name.endswith(".md"):
            continue
        path = os.path.join(directory, name)
        if not _is_prunable_receipt(path, oldest):
            continue
        try:
            os.remove(path)
        except OSError:
            continue
        removed.append(name)
    return removed


def _is_prunable_receipt(path: str, oldest: date) -> bool:
    text = read_document_strict(path)
    receipt = SessionReceipt.from_markdown(text) if text is not None else None
    if receipt is None or receipt.is_pending:
        return False
    when = _as_date(receipt.date)
    return when is not None and when < oldest


def _as_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None
