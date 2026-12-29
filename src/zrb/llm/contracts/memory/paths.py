"""Where the memory-v2 store lives on disk.

One versioned directory holds the store: ``~/.zrb/llm-notes/memory-v2``.
Version segmentation keeps older installs reading ``memory-v1`` safely and makes
rollback instant (point ``LLM_MEMORY_DIR`` at ``~/.zrb/llm-notes/memory-v1``).

Layout:
- ``facts/<id>.md`` — facts, open loops, and learnings
- ``journal/sessions/<id>.md`` — per-conversation logs / archived v1 logs
- ``journal/days/<YYYY-MM-DD>.md`` — permanent daily narratives and scoped handovers
- ``journal/weeks/<YYYY-Www>.md`` — lazy weekly rollups
- ``journal/months/<YYYY-MM>.md`` — lazy monthly rollups
- ``journal/years/<YYYY>.md`` — lazy yearly rollups
- ``.lock`` and ``.state/`` — local write lock and disposable caches (gitignored)

``.version-v2`` at the root of ``LLM_NOTES_DIR`` records that the lossless
v1-to-v2 migration has completed without touching ``.version`` or ``memory-v1/``.
"""

from __future__ import annotations

import hashlib
import os

from zrb.config.config import CFG
from zrb.util.file_lock import FileLockTimeout
from zrb.util.owner_only import makedirs_owner_only, tighten_once, write_text_owner_only

CORE_FILE = "core.md"
FACTS_DIR = "facts"
JOURNAL_DIR = "journal"
DAYS_DIR = "days"
WEEKS_DIR = "weeks"
MONTHS_DIR = "months"
YEARS_DIR = "years"
SESSIONS_DIR = "sessions"
DIARY_DIR = "diary"
WEEK_DIR = "week"
LOG_DIR = "log"
LOCK_FILE = ".lock"
GITIGNORE_FILE = ".gitignore"
STATE_DIR = ".state"
PENDING_DIR = "pending"
NOTES_VERSION_FILE = ".version"
NOTES_V2_VERSION_FILE = ".version-v2"

NOTES_VERSION = "1"
NOTES_V2_VERSION = "2"

_GITIGNORE_ENTRIES = (
    LOCK_FILE,
    f"{STATE_DIR}/",
    f"{JOURNAL_DIR}/{SESSIONS_DIR}/",
)


def memory_dir() -> str:
    """The store's root, absolute, with `~` expanded."""
    return os.path.abspath(os.path.expanduser(CFG.LLM_MEMORY_DIR))


def notes_dir() -> str:
    """The notes directory the store lives inside."""
    return os.path.abspath(os.path.expanduser(CFG.LLM_NOTES_DIR))


def v1_memory_dir() -> str:
    """The previous ``memory-v1`` store inside ``notes_dir()``."""
    return os.path.join(notes_dir(), "memory-v1")


def notes_version_path() -> str:
    return os.path.join(notes_dir(), NOTES_VERSION_FILE)


def notes_v2_version_path() -> str:
    return os.path.join(notes_dir(), NOTES_V2_VERSION_FILE)


def is_converted() -> bool:
    """Whether the legacy notes directory has already been read into a store."""
    try:
        with open(notes_version_path(), encoding="utf-8") as f:
            return bool(f.read().strip())
    except (OSError, UnicodeError):
        return False


def is_v2_converted() -> bool:
    """Whether the v2 store migration has already completed for ``notes_dir()``."""
    try:
        with open(notes_v2_version_path(), encoding="utf-8") as f:
            return bool(f.read().strip())
    except (OSError, UnicodeError):
        return False


def should_convert() -> bool:
    """Whether first use should convert legacy notes into the store."""
    return not is_converted() and is_store_within_notes()


def should_convert_v2() -> bool:
    """Whether first use should migrate ``memory-v1`` into ``memory-v2``."""
    if is_v2_converted() or not is_store_within_notes():
        return False
    if os.path.abspath(memory_dir()) == os.path.abspath(v1_memory_dir()):
        return False
    return os.path.isdir(v1_memory_dir())


def is_store_within_notes() -> bool:
    """Whether the store sits inside the notes directory — the default layout."""
    return _is_within(memory_dir(), notes_dir())


def mark_converted() -> None:
    """Record that legacy notes have been read. Written after the pass."""
    try:
        makedirs_owner_only(notes_dir())
        write_text_owner_only(notes_version_path(), NOTES_VERSION + "\n")
    except OSError:
        pass


def mark_v2_converted() -> None:
    """Record that ``memory-v1 -> memory-v2`` completed without touching ``.version``."""
    try:
        makedirs_owner_only(notes_dir())
        write_text_owner_only(notes_v2_version_path(), NOTES_V2_VERSION + "\n")
    except OSError:
        pass


def core_path() -> str:
    return os.path.join(memory_dir(), CORE_FILE)


def lock_path() -> str:
    return os.path.join(memory_dir(), LOCK_FILE)


def facts_dir() -> str:
    return os.path.join(memory_dir(), FACTS_DIR)


def journal_dir() -> str:
    return os.path.join(memory_dir(), JOURNAL_DIR)


def diary_dir() -> str:
    """Permanent daily journal directory: ``journal/days/``."""
    return os.path.join(journal_dir(), DAYS_DIR)


def week_dir() -> str:
    """Weekly rollup directory: ``journal/weeks/``."""
    return os.path.join(journal_dir(), WEEKS_DIR)


def month_dir() -> str:
    """Monthly rollup directory: ``journal/months/``."""
    return os.path.join(journal_dir(), MONTHS_DIR)


def year_dir() -> str:
    """Yearly rollup directory: ``journal/years/``."""
    return os.path.join(journal_dir(), YEARS_DIR)


def sessions_dir() -> str:
    """Per-conversation session logs directory: ``journal/sessions/``."""
    return os.path.join(journal_dir(), SESSIONS_DIR)


def log_dir() -> str:
    return os.path.join(memory_dir(), LOG_DIR)


def fact_path(fact_id: str) -> str:
    """``facts/<id>.md``."""
    return os.path.join(facts_dir(), f"{_checked_name(fact_id)}.md")


def diary_path(day: str) -> str:
    """``journal/days/<YYYY-MM-DD>.md``."""
    return os.path.join(diary_dir(), f"{_checked_name(day)}.md")


def week_path(week: str) -> str:
    """``journal/weeks/<YYYY-Www>.md``."""
    return os.path.join(week_dir(), f"{_checked_name(week)}.md")


def month_path(month: str) -> str:
    """``journal/months/<YYYY-MM>.md``."""
    return os.path.join(month_dir(), f"{_checked_name(month)}.md")


def year_path(year: str) -> str:
    """``journal/years/<YYYY>.md``."""
    return os.path.join(year_dir(), f"{_checked_name(year)}.md")


def session_path(session_id: str) -> str:
    """``journal/sessions/<session_id>.md``."""
    return os.path.join(sessions_dir(), f"{_checked_name(session_id)}.md")


def log_path(day: str) -> str:
    return os.path.join(log_dir(), f"{_checked_name(day)}.md")


def relative(path: str) -> str:
    """*path* as a search result names it: relative to the store, forward slashes."""
    return os.path.relpath(path, memory_dir()).replace(os.sep, "/")


def state_path(key: str) -> str:
    """A per-conversation state file. *key* is hashed, so no name leaves the store."""
    return os.path.join(memory_dir(), STATE_DIR, f"{_hash_key(key)}.json")


def pending_dir() -> str:
    """Where the turns waiting for a memory review are kept, one file per conversation."""
    return os.path.join(memory_dir(), STATE_DIR, PENDING_DIR)


def pending_path(key: str) -> str:
    """The queue of conversation *key*. Hashed, like `state_path`."""
    return os.path.join(pending_dir(), f"{_hash_key(key)}.json")


def _hash_key(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


def ensure_store() -> str:
    """Create the v2 store directories (owner-only) and `.gitignore` if missing."""
    root = memory_dir()
    for path in (
        root,
        facts_dir(),
        diary_dir(),
        week_dir(),
        month_dir(),
        year_dir(),
        sessions_dir(),
        log_dir(),
    ):
        makedirs_owner_only(path)
    _write_gitignore(root)
    tighten_once(root)
    return root


def prepare() -> str:
    """The store, ready to use: directories created, v1 or legacy notes migrated once."""
    root = ensure_store()
    _convert_once()
    return root


def _is_within(path: str, parent: str) -> bool:
    """Whether *path* is *parent* or sits below it. Different drives are not."""
    try:
        return os.path.commonpath([path, parent]) == parent
    except ValueError:
        return False


def _checked_name(name: str) -> str:
    """*name* if the store can hold it, else `ValueError`."""
    if not name or name in (".", "..") or "\x00" in name or "/" in name or "\\" in name:
        raise ValueError(f"{name!r} is not a name the memory store can hold")
    return name


def _convert_once() -> None:
    """Migrate ``memory-v1`` (preferred) or unconverted legacy notes at most once."""
    if should_convert_v2():
        # Deferred: the migration reads the store, and the store reads this module.
        from zrb.llm.contracts.memory import migrate_v2

        try:
            migrate_v2.convert_v1_if_needed()
        except (OSError, FileLockTimeout):
            pass
        return
    if not should_convert():
        return
    # Deferred: the migration reads the store, and the store reads this module.
    from zrb.llm.contracts.memory import migrate

    try:
        migrate.convert_if_needed()
    except (OSError, FileLockTimeout):
        pass


def _write_gitignore(root: str) -> None:
    """Add this store's entries to `.gitignore`, never rewriting what is there."""
    path = os.path.join(root, GITIGNORE_FILE)
    try:
        with open(path, encoding="utf-8") as f:
            existing = f.read()
    except FileNotFoundError:
        existing = ""
    except (OSError, UnicodeError):
        return
    present = {line.strip() for line in existing.splitlines()}
    missing = [entry for entry in _GITIGNORE_ENTRIES if entry not in present]
    if not missing:
        return
    separator = "" if not existing or existing.endswith("\n") else "\n"
    try:
        write_text_owner_only(path, existing + separator + "\n".join(missing) + "\n")
    except OSError:
        pass
