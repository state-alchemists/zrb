"""Lossless migrator from ``memory-v1`` to ``memory-v2``.

Read-only on ``memory-v1/``: never modifies or deletes any v1 file so older Zrb
installs keep working and rollback is instant (point ``LLM_MEMORY_DIR`` at
``~/.zrb/llm-notes/memory-v1``).

Invariants:
- **Never unpins a pinned claim.** Every active and retired fact, loop,
  learning, cue, tag, evidence, body and metadata field is copied verbatim.
- Migrates ``diary/`` -> ``journal/days/``, ``week/`` -> ``journal/weeks/``,
  ``journal/sessions/`` -> ``journal/sessions/`` (preserving pending receipts),
  and archives ``log/`` -> ``journal/archive/<YYYY-MM-DD>-v1-log.md``
  (permanent, excluded from receipt and log retention pruning).
- Writes ``.version-v2`` in ``LLM_NOTES_DIR`` after the pass finishes, leaving
  ``.version`` untouched for v1 installs. A file this pass could not read does not
  withhold the marker: its name goes into ``.state/migration-skips.json`` so a
  later ``zrb memory migrate`` can name it, instead of re-walking the whole v1
  store on every start and every locked write.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from dataclasses import dataclass, field

from zrb.config.config import CFG
from zrb.llm.contracts.memory import paths, store
from zrb.llm.contracts.memory.model import (
    GLOBAL_SCOPE,
    KIND_FACT,
    KIND_LEARNING,
    KIND_LOOP,
    STATUS_ACTIVE,
    Diary,
    Fact,
    WeekNote,
    date_error,
    format_stamp,
    id_error,
    normalize_scope,
    normalize_when,
    split_document,
    week_error,
)
from zrb.util.owner_only import makedirs_owner_only, write_text_owner_only


@dataclass
class V2MigrationReport:
    """Counts from one ``memory-v1 -> memory-v2`` pass."""

    dry_run: bool
    facts_migrated: int = 0
    loops_migrated: int = 0
    retired_migrated: int = 0
    days_migrated: int = 0
    weeks_migrated: int = 0
    sessions_migrated: int = 0
    logs_archived: int = 0
    skipped_files: list[str] = field(default_factory=list)


def migrate_v1_to_v2(
    v1_dir: str | None = None,
    *,
    dry_run: bool = False,
) -> V2MigrationReport:
    """Losslessly copy *v1_dir* into the active ``memory-v2`` store."""
    if dry_run:
        return _migrate_v1_to_v2_locked(v1_dir, dry_run=True)
    paths.ensure_store()
    with store.locked(migrate=False):
        return _migrate_v1_to_v2_locked(v1_dir, dry_run=False)


def _migrate_v1_to_v2_locked(
    v1_dir: str | None = None,
    *,
    dry_run: bool = False,
) -> V2MigrationReport:
    src = os.path.abspath(os.path.expanduser(v1_dir or paths.v1_memory_dir()))
    report = V2MigrationReport(dry_run=dry_run)
    if not os.path.isdir(src):
        return report

    facts = _collect_v1_facts(src, report)
    days = _collect_v1_days(src, report)
    weeks = _collect_v1_weeks(src, report)
    sessions = _collect_v1_sessions(src, report)
    archived_logs = _collect_v1_logs(src, report)

    if dry_run:
        return report

    _write_v2_artifacts(facts, days, weeks, sessions, archived_logs)
    store.git_commit(
        f"migrate: v1 -> v2 ({report.facts_migrated} facts, "
        f"{report.loops_migrated} loops, {report.days_migrated} days, "
        f"{report.weeks_migrated} weeks)"
    )
    if _is_default_v2_layout(src):
        _record_skipped_files(report)
        paths.mark_v2_converted()
    return report


_SKIP_LEDGER_FILENAME = "migration-skips.json"


def _skip_ledger_path() -> str:
    return os.path.join(paths.memory_dir(), paths.STATE_DIR, _SKIP_LEDGER_FILENAME)


def _record_skipped_files(report: V2MigrationReport) -> None:
    """Keep the names of the v1 files this pass could not read, for a later retry.

    The marker is evidence the conversion ran, not that every file parsed. One
    unreadable file must not withhold it: that re-walks the whole v1 store on
    every start and every locked write, and the claim stays out of the store
    either way. Keeping the names means ``zrb memory migrate`` can still say what
    it could not read.
    """
    path = _skip_ledger_path()
    try:
        if not report.skipped_files:
            if os.path.exists(path):
                os.remove(path)
            return
        makedirs_owner_only(os.path.dirname(path))
        write_text_owner_only(
            path,
            json.dumps({"skipped": sorted(report.skipped_files)}, indent=2) + "\n",
        )
    except OSError:
        # The ledger is a convenience; the marker is written either way.
        pass


def _is_default_v2_layout(src: str) -> bool:
    return (
        paths.is_store_within_notes()
        and os.path.abspath(src) == os.path.abspath(paths.v1_memory_dir())
        and os.path.abspath(paths.memory_dir()) != os.path.abspath(src)
    )


def convert_v1_if_needed() -> None:
    """Migrate ``memory-v1`` into ``memory-v2`` on first use, once."""
    if not paths.should_convert_v2():
        return
    paths.ensure_store()
    with store.locked(migrate=False):
        convert_v1_if_needed_locked()


def convert_v1_if_needed_locked() -> None:
    """Migrate ``memory-v1`` into ``memory-v2`` while the caller holds the lock."""
    if not paths.should_convert_v2():
        return
    report = _migrate_v1_to_v2_locked(paths.v1_memory_dir(), dry_run=False)
    if report.skipped_files:
        CFG.LOGGER.warning(
            "Memory v2 migration could not read %d v1 file(s); their names are "
            "kept in %s. Fix them and run `zrb memory migrate` to import them.",
            len(report.skipped_files),
            _skip_ledger_path(),
        )


def _write_v2_artifacts(
    facts: list[Fact],
    days: list[Diary],
    weeks: list[WeekNote],
    sessions: list[tuple[str, str]],
    archived_logs: list[tuple[str, str]],
) -> None:
    _write_v2_facts(facts)
    _write_v2_days(days)
    _write_v2_weeks(weeks)
    _write_v2_documents(sessions, paths.session_path)
    _write_v2_documents(archived_logs, paths.archive_path)


def _write_v2_facts(facts: list[Fact]) -> None:
    written = {f.id for f in store.load_facts(include_retired=True)}
    for fact in facts:
        if fact.id not in written:
            store.save_fact(fact)
            written.add(fact.id)


def _write_v2_days(days: list[Diary]) -> None:
    written: set[str] = set()
    for day in days:
        if (
            day.id not in written
            and store.load_diary(day.id, include_retired=True) is None
        ):
            store.save_diary(day)
            written.add(day.id)


def _write_v2_weeks(weeks: list[WeekNote]) -> None:
    written: set[str] = set()
    for week in weeks:
        if week.id not in written and store.load_week(week.id) is None:
            store.save_week(week)
            written.add(week.id)


def _write_v2_documents(
    documents: list[tuple[str, str]], path_for: Callable[[str], str]
) -> None:
    written: set[str] = set()
    for doc_id, markdown in documents:
        target = path_for(doc_id)
        if doc_id not in written and not os.path.exists(target):
            store.write_document(target, markdown)
            written.add(doc_id)


def _collect_v1_facts(src: str, report: V2MigrationReport) -> list[Fact]:
    directory = os.path.join(src, "facts")
    if not os.path.isdir(directory):
        return []
    seen = {f.id for f in store.load_facts(include_retired=True)}
    found: list[Fact] = []
    for name in sorted(os.listdir(directory)):
        if not name.endswith(".md") or name.startswith("."):
            continue
        fact = _parse_v1_fact(os.path.join(directory, name), name)
        if fact is None:
            report.skipped_files.append(f"facts/{name}")
            continue
        if fact.id in seen:
            continue
        seen.add(fact.id)
        found.append(fact)
        _count_migrated_fact(fact, report)
    return found


def _parse_v1_fact(path: str, name: str) -> Fact | None:
    text = store.read_document_strict(path)
    if text is None:
        return None
    front, body = split_document(text)
    stem = name.removesuffix(".md")
    fact_id = front.get("id", stem).strip()
    claim = front.get("claim", "").strip()
    if not fact_id or not claim or id_error(fact_id) is not None or fact_id != stem:
        return None
    raw_kind = front.get("kind", KIND_FACT).strip().lower()
    if raw_kind in (KIND_LOOP, KIND_LEARNING):
        kind = raw_kind
    else:
        kind = KIND_FACT
    return Fact(
        id=fact_id,
        claim=claim,
        kind=kind,
        scope=normalize_scope(front.get("scope", GLOBAL_SCOPE)),
        status=front.get("status", STATUS_ACTIVE).strip() or STATUS_ACTIVE,
        pin=front.get("pin", "").strip().lower() == "true",
        tags=tuple(_split_csv(front.get("tags", ""))),
        cues=tuple(_split_csv(front.get("cues", ""))),
        closed_set=front.get("closed_set", "").strip().lower() == "true",
        applies_when=front.get("applies_when", "").strip(),
        when=normalize_when(front.get("when", "")),
        until=front.get("until", "").strip(),
        evidence=front.get("evidence", "").strip() if kind == KIND_LEARNING else "",
        source=front.get("source", "migrated").strip() or "migrated",
        updated=front.get("updated", format_stamp()).strip(),
        reason=front.get("reason", "").strip(),
        retired_on=front.get("retired_on", "").strip(),
        retired_by=front.get("retired_by", "").strip(),
        body=body,
    )


def _count_migrated_fact(fact: Fact, report: V2MigrationReport) -> None:
    if not fact.is_active:
        report.retired_migrated += 1
        return
    if fact.kind == KIND_LOOP:
        report.loops_migrated += 1
    else:
        report.facts_migrated += 1


def _collect_v1_days(src: str, report: V2MigrationReport) -> list[Diary]:
    directory = os.path.join(src, "diary")
    if not os.path.isdir(directory):
        return []
    seen: set[str] = set()
    found: list[Diary] = []
    for name in sorted(os.listdir(directory)):
        if not name.endswith(".md") or name.startswith("."):
            continue
        stem = name.removesuffix(".md")
        text = store.read_document_strict(os.path.join(directory, name))
        entry = Diary.from_markdown(text) if text is not None else None
        if entry is None or entry.id != stem or date_error(entry.id) is not None:
            report.skipped_files.append(f"diary/{name}")
            continue
        if (
            entry.id in seen
            or store.load_diary(entry.id, include_retired=True) is not None
        ):
            continue
        seen.add(entry.id)
        found.append(entry)
        report.days_migrated += 1
    return found


def _collect_v1_weeks(src: str, report: V2MigrationReport) -> list[WeekNote]:
    directory = os.path.join(src, "week")
    if not os.path.isdir(directory):
        return []
    seen: set[str] = set()
    found: list[WeekNote] = []
    for name in sorted(os.listdir(directory)):
        if not name.endswith(".md") or name.startswith("."):
            continue
        stem = name.removesuffix(".md")
        text = store.read_document_strict(os.path.join(directory, name))
        note = WeekNote.from_markdown(text) if text is not None else None
        if note is None or note.id != stem or week_error(note.id) is not None:
            report.skipped_files.append(f"week/{name}")
            continue
        if note.id in seen or store.load_week(note.id) is not None:
            continue
        seen.add(note.id)
        found.append(note)
        report.weeks_migrated += 1
    return found


def _collect_v1_sessions(src: str, report: V2MigrationReport) -> list[tuple[str, str]]:
    directory = os.path.join(src, paths.JOURNAL_DIR, paths.SESSIONS_DIR)
    if not os.path.isdir(directory):
        return []
    seen: set[str] = set()
    found: list[tuple[str, str]] = []
    for name in sorted(os.listdir(directory)):
        if not name.endswith(".md") or name.startswith("."):
            continue
        text = store.read_document_strict(os.path.join(directory, name))
        if text is None:
            report.skipped_files.append(f"journal/sessions/{name}")
            continue
        session_id = name.removesuffix(".md")
        if session_id in seen or os.path.exists(paths.session_path(session_id)):
            continue
        seen.add(session_id)
        found.append((session_id, text))
        report.sessions_migrated += 1
    return found


def _collect_v1_logs(src: str, report: V2MigrationReport) -> list[tuple[str, str]]:
    directory = os.path.join(src, "log")
    if not os.path.isdir(directory):
        return []
    seen: set[str] = set()
    archived: list[tuple[str, str]] = []
    for name in sorted(os.listdir(directory)):
        if not name.endswith(".md") or name.startswith("."):
            continue
        text = store.read_document_strict(os.path.join(directory, name))
        if text is None:
            report.skipped_files.append(f"log/{name}")
            continue
        cleaned = text.strip()
        if not cleaned:
            continue
        day_id = name.removesuffix(".md")
        archive_id = f"{day_id}-v1-log"
        if archive_id in seen or os.path.exists(paths.archive_path(archive_id)):
            continue
        seen.add(archive_id)
        doc = (
            "---\n"
            f"id: {archive_id}\n"
            f"date: {day_id}\n"
            "kind: v1-log-archive\n"
            "source: migrated-v1-log\n"
            "---\n"
            f"{cleaned}\n"
        )
        archived.append((archive_id, doc))
        report.logs_archived += 1
    return archived


def _split_csv(raw: str) -> list[str]:
    seen: list[str] = []
    for item in raw.split(","):
        cleaned = item.strip()
        if cleaned and cleaned not in seen:
            seen.append(cleaned)
    return seen
