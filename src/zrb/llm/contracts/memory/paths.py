"""Where the memory lives on disk.

One directory holds four kinds of file and a lock. This module is the only place
that knows their names, so the tools, the renderer and the migration cannot drift
apart: a path is derived from an id or a date, never supplied by a model.

The store sits *inside* the notes directory, under a version segment:
``~/.zrb/llm-notes/memory-v1``. Two zrb installs share this machine — pipx and a
development checkout — and a versioned directory is what keeps an older install
from reading a newer format as its own: it looks for the version it understands
and leaves the rest alone. Keeping it inside the notes directory means one
directory to back up, and the notes it was converted from stay beside it.

``.version`` at the root of the notes directory records that the conversion ran,
which is a different question from which schema the store speaks — that one the
directory name already answers. Neither has to agree with the other, which is the
point of keeping them apart.
"""

from __future__ import annotations

import hashlib
import os

from zrb.config.config import CFG
from zrb.util.file_lock import FileLockTimeout
from zrb.util.owner_only import makedirs_owner_only, tighten_once, write_text_owner_only

LEGACY_CORE_FILE = "core.md"
_LEGACY_CORE_PREFIXES = ("## Always", "## Open loops")

FACTS_DIR = "facts"
DIARY_DIR = "diary"
WEEK_DIR = "week"
LOG_DIR = "log"
JOURNAL_DIR = "journal"
DAYS_DIR = "days"
WEEKS_DIR = "weeks"
YEARS_DIR = "years"
SESSIONS_DIR = "sessions"
ARCHIVE_DIR = "archive"
LOCK_FILE = ".lock"
GITIGNORE_FILE = ".gitignore"
STATE_DIR = ".state"
NOTES_VERSION_FILE = ".version"
NOTES_V2_VERSION_FILE = ".version-v2"

# What a converted notes directory says. A marker is evidence that somebody has
# already read these notes, so it is written only after a conversion finished; a
# value this build does not know is left alone rather than converted again.
NOTES_VERSION = "1"
NOTES_V2_VERSION = "2"

# What git must never track: the lock is a descriptor, the state directory is
# this machine's bookkeeping, and session receipts are short-lived conversation
# logs pruned by retention rather than permanent history. Entries are appended
# to any `.gitignore` already there, never written over it.
_GITIGNORE_ENTRIES = (
    LOCK_FILE,
    f"{STATE_DIR}/",
    f"{JOURNAL_DIR}/{SESSIONS_DIR}/",
)


def memory_dir() -> str:
    """The store's root, absolute, with `~` expanded."""
    return os.path.abspath(os.path.expanduser(CFG.LLM_MEMORY_DIR))


def notes_dir() -> str:
    """The directory the store was converted from, and lives inside."""
    return os.path.abspath(os.path.expanduser(CFG.LLM_NOTES_DIR))


def notes_version_path() -> str:
    return os.path.join(notes_dir(), NOTES_VERSION_FILE)


def v1_memory_dir() -> str:
    """The previous ``memory-v1`` store inside ``notes_dir()``."""
    return os.path.join(notes_dir(), "memory-v1")


def notes_v2_version_path() -> str:
    return os.path.join(notes_dir(), NOTES_V2_VERSION_FILE)


def is_v2_converted() -> bool:
    """Whether the ``memory-v1 -> memory-v2`` migration completed."""
    try:
        with open(notes_v2_version_path(), encoding="utf-8") as f:
            return bool(f.read().strip())
    except (OSError, UnicodeError):
        return False


def should_convert_v2() -> bool:
    """Whether first use should migrate ``memory-v1`` into ``memory-v2``."""
    if is_v2_converted() or not is_store_within_notes():
        return False
    if os.path.abspath(memory_dir()) == os.path.abspath(v1_memory_dir()):
        return False
    return os.path.isdir(v1_memory_dir())


def mark_v2_converted() -> None:
    """Record that ``memory-v1 -> memory-v2`` completed without touching ``.version``."""
    try:
        makedirs_owner_only(notes_dir())
        write_text_owner_only(notes_v2_version_path(), NOTES_V2_VERSION + "\n")
    except OSError:
        pass


def is_converted() -> bool:
    """Whether the notes directory has already been read into a store.

    Any marker counts. A value this build does not recognise belongs to a newer
    zrb, and reading those notes again with an older idea of them is the one
    mistake here that loses data.

    A marker that will not decode as UTF-8 says nothing either way: it names no
    version this build could trust, and a bad byte in the notes directory must
    not take a turn down, so it reads as absent and the notes convert again —
    a walk, not a duplicate.
    """
    try:
        with open(notes_version_path(), encoding="utf-8") as f:
            return bool(f.read().strip())
    except (OSError, UnicodeError):
        return False


def should_convert() -> bool:
    """Whether first use should convert: unconverted notes, and a store inside them.

    The second half keeps the trigger where it belongs. A user who pointed
    `LLM_MEMORY_DIR` somewhere else — a checkout, a temporary store, a test —
    gets no surprise conversion of their notes into it, and `zrb memory migrate`
    remains the explicit way to do that.

    A notes directory that already completed ``memory-v1 -> memory-v2``
    migration (``.version-v2``) or holds a ``memory-v1`` store while running in
    v2 layout never falls back to legacy notes conversion.
    """
    if is_converted() or not is_store_within_notes():
        return False
    if is_v2_converted():
        return False
    if not is_v1_layout() and os.path.isdir(v1_memory_dir()):
        return False
    return True


def is_store_within_notes() -> bool:
    """Whether the store sits inside the notes directory — the default layout.

    The audit trail asks the same question: in this layout the store belongs in
    the notes repository above it, and anywhere else it keeps one of its own.
    """
    return _is_within(memory_dir(), notes_dir())


def mark_converted() -> None:
    """Record that the notes have been read. Written after the pass, never before."""
    try:
        makedirs_owner_only(notes_dir())
        write_text_owner_only(notes_version_path(), NOTES_VERSION + "\n")
    except OSError:
        # Without the marker the next start converts again; every id it would
        # write already exists, so that costs a walk, not a duplicate.
        pass


def lock_path() -> str:
    return os.path.join(memory_dir(), LOCK_FILE)


def facts_dir() -> str:
    return os.path.join(memory_dir(), FACTS_DIR)


def is_v1_layout() -> bool:
    """Whether the active store uses the v1 ``diary/`` + ``week/`` layout.

    Users who explicitly point ``LLM_MEMORY_DIR`` at ``memory-v1`` (or an
    existing v1 store containing ``diary/`` or ``week/`` without
    ``journal/days/``) keep reading and writing the v1 layout instead of seeing
    an empty ``journal/days/`` view or mixing v2 folders into ``memory-v1``.
    """
    root = memory_dir()
    if os.path.basename(root) == "memory-v1":
        return True
    has_v1_dirs = os.path.isdir(os.path.join(root, DIARY_DIR)) or os.path.isdir(
        os.path.join(root, WEEK_DIR)
    )
    has_v2_days = os.path.isdir(os.path.join(root, JOURNAL_DIR, DAYS_DIR))
    return has_v1_dirs and not has_v2_days


def diary_dir() -> str:
    """Permanent daily journal directory: ``journal/days/`` (or ``diary/`` on v1)."""
    if is_v1_layout():
        return os.path.join(memory_dir(), DIARY_DIR)
    return os.path.join(journal_dir(), DAYS_DIR)


def week_dir() -> str:
    """Weekly rollup directory: ``journal/weeks/`` (or ``week/`` on v1)."""
    if is_v1_layout():
        return os.path.join(memory_dir(), WEEK_DIR)
    return os.path.join(journal_dir(), WEEKS_DIR)


def year_dir() -> str:
    """Yearly rollup directory: ``journal/years/``."""
    return os.path.join(journal_dir(), YEARS_DIR)


def log_dir() -> str:
    return os.path.join(memory_dir(), LOG_DIR)


def fact_path(fact_id: str) -> str:
    """``facts/<id>.md``.

    *fact_id* is checked, not trusted: the tools validate it, and this refuses
    anything a filesystem would read as a path even when a caller skipped that
    check. `Fact` ids never hold a separator, so a value that does is a bug or an
    attack, and a join is the wrong place to discover it.
    """
    return os.path.join(facts_dir(), f"{_checked_name(fact_id)}.md")


def diary_path(day: str) -> str:
    """``journal/days/<YYYY-MM-DD>.md``."""
    return os.path.join(diary_dir(), f"{_checked_name(day)}.md")


def week_path(week: str) -> str:
    """``journal/weeks/<YYYY-Www>.md``."""
    return os.path.join(week_dir(), f"{_checked_name(week)}.md")


def year_path(year: str) -> str:
    """``journal/years/<YYYY>.md``."""
    return os.path.join(year_dir(), f"{_checked_name(year)}.md")


def session_path(session_id: str) -> str:
    """``journal/sessions/<session_id>.md``."""
    return os.path.join(sessions_dir(), f"{_checked_name(session_id)}.md")


def archive_dir() -> str:
    """Permanent archive for migrated v1 logs: ``journal/archive/``."""
    return os.path.join(journal_dir(), ARCHIVE_DIR)


def archive_path(name: str) -> str:
    """``journal/archive/<name>.md`` — never pruned by receipt or log retention."""
    return os.path.join(archive_dir(), f"{_checked_name(name)}.md")


def log_path(day: str) -> str:
    return os.path.join(log_dir(), f"{_checked_name(day)}.md")


def relative(path: str) -> str:
    """*path* as a search result names it: relative to the store, forward slashes."""
    return os.path.relpath(path, memory_dir()).replace(os.sep, "/")


def state_path(key: str) -> str:
    """A per-conversation state file. *key* is hashed, so no name leaves the store."""
    return os.path.join(memory_dir(), STATE_DIR, f"{_hash_key(key)}.json")


def journal_dir() -> str:
    """What a session wrote, kept with the notes rather than with the machine.

    The days, weeks, years and the archive are committed: a day is a claim about
    a conversation, and the store's history is where claims live. `journal/sessions/`
    under it is not — retention deletes a receipt once every turn on it is settled.
    """
    return os.path.join(memory_dir(), JOURNAL_DIR)


def sessions_dir() -> str:
    """Where the session receipts are kept, one page per conversation."""
    return os.path.join(journal_dir(), SESSIONS_DIR)


def receipt_stem(key: str) -> str:
    """The receipt of conversation *key*, by its file name: the hashed key.

    The raw key never reaches the store, so this stem is the only name a receipt
    has: a page that outlived the conversation is readable without knowing it.
    """
    return _hash_key(key)


def receipt_path(key: str) -> str:
    """``journal/sessions/<hash16>.md`` — the queue of conversation *key*."""
    return os.path.join(sessions_dir(), f"{receipt_stem(key)}.md")


def _hash_key(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


def ensure_store() -> str:
    """Create the store's directories (and its git repository) if they are missing.

    Owner-only, like every other place zrb keeps private text: a memory holds
    what the user told the agent, and a `0755` directory on a shared machine
    lists it to every local account. `tighten_once` narrows a store created by an
    earlier build, once, and the marker it leaves records that it did.

    Idempotent, and cheap enough to call before every read: an unwritten memory is
    empty, not broken.
    """
    root = memory_dir()
    v1_mode = is_v1_layout()
    dirs = [root, facts_dir(), diary_dir(), week_dir(), log_dir(), sessions_dir()]
    if not v1_mode:
        dirs.append(year_dir())
    for path in dirs:
        makedirs_owner_only(path)
    _write_gitignore(root)
    tighten_once(root)
    return root


def prepare() -> str:
    """The store, ready to use: directories created, unconverted notes read once.

    Every entry point that reads or writes the memory calls this instead of
    `ensure_store`, and the lock's own path deliberately does not: converting
    takes the lock, so a trigger inside `ensure_store` would re-enter it.
    """
    root = ensure_store()
    _convert_once()
    if not is_v1_layout():
        _remove_legacy_core(root)
    return root


def _remove_legacy_core(root: str) -> None:
    """Delete a stale generated ``core.md`` left by an earlier build, best-effort.

    Only removes a regular file whose content is empty or starts with a generated
    core section heading, so a hand-written file placed in a custom store is
    never touched.
    """
    legacy = os.path.join(root, LEGACY_CORE_FILE)
    if not os.path.isfile(legacy) or os.path.islink(legacy):
        return
    try:
        with open(legacy, encoding="utf-8") as f:
            head = f.read(64).lstrip()
    except (OSError, UnicodeError):
        return
    if head and not head.startswith(_LEGACY_CORE_PREFIXES):
        return
    try:
        os.remove(legacy)
    except OSError:
        return
    # Deferred: audit_trail imports this module; runs only when retiring core.md.
    from zrb.llm.contracts.memory import audit_trail

    audit_trail.git_commit_tracked_deletion(
        LEGACY_CORE_FILE, "memory: retire generated core.md"
    )


def _is_within(path: str, parent: str) -> bool:
    """Whether *path* is *parent* or sits below it. Different drives are not."""
    try:
        return os.path.commonpath([path, parent]) == parent
    except ValueError:
        return False


def _checked_name(name: str) -> str:
    """*name* if the store can hold it, else `ValueError`.

    A name is one path component: no separator of either platform's flavour, no
    `.`/`..`, no NUL. Checking both separators on every platform is deliberate —
    a store written on Windows and read on Linux must refuse the same names.
    """
    if not name or name in (".", "..") or "\x00" in name or "/" in name or "\\" in name:
        raise ValueError(f"{name!r} is not a name the memory store can hold")
    return name


def convert_v2_locked() -> None:
    """Run ``memory-v1 -> memory-v2`` migration while the caller holds the lock."""
    if not should_convert_v2():
        return
    # Deferred: the migration reads the store, and the store reads this module.
    from zrb.llm.contracts.memory import migrate_v2

    migrate_v2.convert_v1_if_needed_locked()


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
        # A store that cannot be written is reported by the write that fails; a
        # first turn should not die because the conversion could not run.
        pass


def _write_gitignore(root: str) -> None:
    """Add this store's entries to `.gitignore`, never rewriting what is there.

    A user may configure `LLM_MEMORY_DIR` to a directory with its own ignore
    rules — `secrets.md`, say. Rewriting the file would un-ignore that file, and
    the next `git_commit`'s `git add -A` would then commit it into the store's
    audit repository. Appending only the missing lines keeps both promises: the
    lock and the state directory stay untracked, and nothing a human excluded
    becomes tracked.
    """
    path = os.path.join(root, GITIGNORE_FILE)
    try:
        with open(path, encoding="utf-8") as f:
            existing = f.read()
    except FileNotFoundError:
        existing = ""
    except (OSError, UnicodeError):
        # An ignore file that cannot be read or decoded is left as it is: its
        # entries are the user's bytes, and rewriting them from a half-decoded
        # read would drop whichever ones did not decode. The store still works;
        # only this file keeps whatever rules it already had.
        return
    present = {line.strip() for line in existing.splitlines()}
    missing = [entry for entry in _GITIGNORE_ENTRIES if entry not in present]
    if not missing:
        return
    separator = "" if not existing or existing.endswith("\n") else "\n"
    try:
        write_text_owner_only(path, existing + separator + "\n".join(missing) + "\n")
    except OSError:
        # A store that cannot be written is reported when the write is attempted,
        # not here: rendering a missing file must stay harmless.
        pass
