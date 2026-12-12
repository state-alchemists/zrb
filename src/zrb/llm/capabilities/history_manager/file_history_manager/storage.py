"""Path resolution, containment checks, atomic JSON writes, and file metadata."""

import json
import os
import tempfile
import time

from zrb.context.any_context import zrb_print
from zrb.llm.capabilities.history_manager.archive_layout import ARCHIVE_DIR_NAME
from zrb.llm.contracts.util.subagent_session_naming import (
    SUBAGENT_HISTORY_SUBDIR,
    parse_delegated_session,
)
from zrb.util.owner_only import makedirs_owner_only
from zrb.util.string.name import safe_segment

BACKUP_DIR_NAME = "backups"
"""Subdirectory of the history directory holding timestamped backups.

Backups live apart from live transcripts so rotation cannot mistake a
timestamped conversation name for a backup, and search/listing never offer a
backup as a conversation.
"""

# Transient Windows sharing errors (`WinError 5` / `WinError 32`) can occur
# when concurrent `os.replace` calls target the same path.
_WINDOWS_REPLACE_ATTEMPTS = 8
_WINDOWS_REPLACE_BASE_DELAY_SECONDS = 0.01


def is_zrb_owned_history_entry(name: str) -> bool:
    """Whether *name*, a direct child of the history directory, is zrb's own.

    Used to narrow permissions on pre-existing history directories without
    touching unrelated user content.
    """
    return name.endswith(".json") or name in (
        SUBAGENT_HISTORY_SUBDIR,
        ARCHIVE_DIR_NAME,
        BACKUP_DIR_NAME,
    )


def resolve_conversation_read_path(
    history_dir: str, conversation_name: str
) -> tuple[str, float | None]:
    """Return the conversation path and its mtime, falling back to flat layout."""
    file_path = get_conversation_file_path(history_dir, conversation_name)
    mtime = get_file_mtime(file_path)
    if mtime is not None:
        return file_path, mtime
    legacy_path = get_legacy_conversation_file_path(history_dir, conversation_name)
    if os.path.exists(legacy_path):
        return legacy_path, get_file_mtime(legacy_path)
    return file_path, None


def get_conversation_file_path(history_dir: str, conversation_name: str) -> str:
    """Return the canonical path for *conversation_name* inside *history_dir*."""
    safe_name = safe_segment(conversation_name)
    delegated = parse_delegated_session(safe_name)
    if delegated is not None:
        return os.path.join(
            history_dir,
            SUBAGENT_HISTORY_SUBDIR,
            safe_segment(delegated[1]),
            f"{safe_name}.json",
        )
    return os.path.join(history_dir, f"{safe_name}.json")


def get_legacy_conversation_file_path(history_dir: str, conversation_name: str) -> str:
    """Return the flat root location for a conversation transcript."""
    return os.path.join(history_dir, f"{safe_segment(conversation_name)}.json")


def get_backup_root(history_dir: str) -> str:
    """Return ``backups/`` when it resolves inside *history_dir*, else ``""``."""
    backup_root = os.path.join(history_dir, BACKUP_DIR_NAME)
    if not is_path_within(history_dir, backup_root):
        zrb_print(
            f"Warning: Refusing to use a history backup root outside "
            f"{history_dir}: {backup_root}",
            plain=True,
        )
        return ""
    return backup_root


def get_backup_directory(history_dir: str, conversation_name: str) -> str:
    """Return the backup directory for *conversation_name*, or ``""`` if unsafe."""
    key = safe_segment(conversation_name)
    if key in (".", ".."):
        return ""
    backup_root = get_backup_root(history_dir)
    if not backup_root:
        return ""
    directory = os.path.join(backup_root, key)
    if not is_path_within(backup_root, directory):
        zrb_print(
            f"Warning: Refusing to write history backups outside "
            f"{backup_root}: {directory}",
            plain=True,
        )
        return ""
    return directory


def list_backup_directories(history_dir: str) -> list[str]:
    """Return every non-symlink per-conversation directory under ``backups/``."""
    backup_root = get_backup_root(history_dir)
    if not backup_root:
        return []
    try:
        with os.scandir(backup_root) as entries:
            return [
                entry.path for entry in entries if entry.is_dir(follow_symlinks=False)
            ]
    except OSError:
        return []


def write_json_atomically(file_path: str, data: object) -> str | None:
    """Atomically write *data* as JSON to *file_path*; return *file_path* or ``None``.

    Creates an owner-only, ``O_EXCL`` temporary file in the destination
    directory via ``tempfile.mkstemp`` and publishes it with ``os.replace``.
    """
    directory = os.path.dirname(file_path)
    tmp_path: str | None = None
    try:
        makedirs_owner_only(directory)
        descriptor, tmp_path = tempfile.mkstemp(
            dir=directory, prefix=".zrb-history-", suffix=".tmp"
        )
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(data, stream, indent=2)
        _replace_file(tmp_path, file_path)
        tmp_path = None
        return file_path
    except OSError as e:
        zrb_print(f"Error: Failed to save history to {file_path}: {e}", plain=True)
        return None
    finally:
        if tmp_path is not None:
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def get_file_mtime(file_path: str) -> float | None:
    """Return the modification time of *file_path*, or ``None`` if unreadable."""
    try:
        return os.path.getmtime(file_path)
    except OSError:
        return None


def get_file_stat(file_path: str) -> tuple[float, int] | None:
    """Return ``(mtime, size)`` for *file_path*, or ``None`` if unreadable."""
    try:
        stat = os.stat(file_path)
    except OSError:
        return None
    return stat.st_mtime, stat.st_size


def is_file_older_than(path: str, cutoff: float) -> bool:
    """Whether *path* exists and its mtime is strictly before *cutoff*."""
    try:
        return os.stat(path).st_mtime < cutoff
    except OSError:
        return False


def get_newest_mtime(path: str) -> float:
    """Return the newest mtime of *path* or any regular direct child file.

    Returns ``inf`` when *path* cannot be stat'd so callers treat unknown age
    as keep rather than expired.
    """
    try:
        newest = os.stat(path).st_mtime
    except OSError:
        return float("inf")
    try:
        with os.scandir(path) as entries:
            for entry in entries:
                try:
                    if entry.is_file(follow_symlinks=False):
                        newest = max(newest, entry.stat(follow_symlinks=False).st_mtime)
                except OSError:
                    continue
    except OSError:
        return newest
    return newest


def is_path_within(directory: str, path: str) -> bool:
    """Whether *path* stays inside *directory* after resolving symlinks."""
    root = os.path.realpath(directory)
    candidate = os.path.realpath(path)
    try:
        return os.path.commonpath([root, candidate]) == root
    except ValueError:
        # Different drives on Windows have no common path.
        return False


def _replace_file(source: str, target: str) -> None:
    """Replace *target* with *source*, retrying transient Windows sharing errors."""
    attempts = _WINDOWS_REPLACE_ATTEMPTS if os.name == "nt" else 1
    for attempt in range(attempts):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if attempt + 1 >= attempts:
                raise
            time.sleep(_WINDOWS_REPLACE_BASE_DELAY_SECONDS * (attempt + 1))
