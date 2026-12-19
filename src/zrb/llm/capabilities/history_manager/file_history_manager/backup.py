"""Timestamped conversation backup creation, rotation, and deletion."""

import json
import os
import shutil
from collections.abc import Callable
from datetime import datetime

from zrb.context.any_context import zrb_print
from zrb.llm.capabilities.history_manager.file_history_manager.storage import (
    BACKUP_DIR_NAME,
    get_backup_directory,
    get_backup_root,
    is_path_within,
    write_json_atomically,
)
from zrb.util.owner_only import DIR_MODE, FILE_MODE
from zrb.util.string.name import safe_segment

_MAX_PUBLISH_ATTEMPTS = 100


def write_conversation_backup(
    history_dir: str, conversation_name: str, timestamp: datetime, data: object
) -> str | None:
    """Write one timestamped backup; return its filename, or ``None`` on failure.

    On POSIX, opens the directory chain with ``O_NOFOLLOW`` descriptors and
    publishes the temporary file relative to the conversation descriptor so a
    symlink planted after path checks cannot redirect the write. Other
    platforms use the path-based atomic writer.
    """
    if (
        os.name != "posix"
        or not hasattr(os, "O_DIRECTORY")
        or not hasattr(os, "O_NOFOLLOW")
    ):
        return _write_backup_via_path(history_dir, conversation_name, timestamp, data)
    # Check the root by name first so a symlinked `backups/` emits a clear warning.
    if not get_backup_root(history_dir):
        return None
    key = safe_segment(conversation_name)
    if key in (".", ".."):
        return None
    return _write_backup_via_descriptors(
        history_dir, key, conversation_name, timestamp, data
    )


def rotate_conversation_backups(
    history_dir: str, conversation_name: str, keep: int
) -> None:
    """Keep the *keep* newest backups inside *conversation_name*'s backup directory."""
    if keep < 0:
        return
    directory = get_backup_directory(history_dir, conversation_name)
    if not directory:
        return
    try:
        names = [name for name in os.listdir(directory) if name.endswith(".json")]
    except OSError:
        return
    if len(names) <= keep:
        return
    # ISO-8601 filenames sort chronologically, independent of filesystem mtime granularity.
    names.sort(reverse=True)
    for name in names[keep:]:
        try:
            os.remove(os.path.join(directory, name))
        except OSError:
            continue


def delete_conversation_backups(history_dir: str, conversation_name: str) -> None:
    """Delete the backup directory belonging to *conversation_name*."""
    directory = get_backup_directory(history_dir, conversation_name)
    if not directory:
        return
    shutil.rmtree(directory, ignore_errors=True)


def _write_backup_via_path(
    history_dir: str, conversation_name: str, timestamp: datetime, data: object
) -> str | None:
    """Path-based backup writer for platforms without ``O_DIRECTORY``/``O_NOFOLLOW``."""
    path = _get_backup_file_path(history_dir, conversation_name, timestamp)
    if not path:
        return None
    if write_json_atomically(path, data) is None:
        return None
    return os.path.basename(path)


def _write_backup_via_descriptors(
    history_dir: str,
    key: str,
    conversation_name: str,
    timestamp: datetime,
    data: object,
) -> str | None:
    """Open ``history_dir/backups/<key>`` with ``O_NOFOLLOW`` descriptors and write."""
    try:
        history_fd = os.open(history_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError as e:
        return _report_backup_failure(conversation_name, e)
    try:
        backups_fd = _open_owned_directory(history_fd, BACKUP_DIR_NAME)
        try:
            conversation_fd = _open_owned_directory(backups_fd, key)
            try:
                return _write_backup_at_fd(
                    conversation_fd, conversation_name, timestamp, data
                )
            finally:
                os.close(conversation_fd)
        finally:
            os.close(backups_fd)
    except OSError as e:
        return _report_backup_failure(conversation_name, e)
    finally:
        os.close(history_fd)


def _write_backup_at_fd(
    directory_fd: int,
    conversation_name: str,
    timestamp: datetime,
    data: object,
) -> str | None:
    """Write and atomically publish a backup inside *directory_fd*."""
    tmp_name: str | None = None
    try:
        descriptor, tmp_name = _create_backup_temp_file(directory_fd)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(data, stream, indent=2)
        name = _publish_backup_file(directory_fd, tmp_name, timestamp)
        tmp_name = None
        return name
    except OSError as e:
        return _report_backup_failure(conversation_name, e)
    finally:
        if tmp_name is not None:
            try:
                os.unlink(tmp_name, dir_fd=directory_fd)
            except OSError:
                pass


def _publish_backup_file(directory_fd: int, tmp_name: str, timestamp: datetime) -> str:
    """Publish *tmp_name* under an unused timestamped filename in *directory_fd*."""
    for _ in range(_MAX_PUBLISH_ATTEMPTS):
        name = _get_backup_file_name(
            timestamp,
            lambda candidate: _has_directory_entry(directory_fd, candidate),
        )
        try:
            # Hard-linking publishes atomically and refuses an existing destination.
            os.link(
                tmp_name,
                name,
                src_dir_fd=directory_fd,
                dst_dir_fd=directory_fd,
            )
            try:
                os.unlink(tmp_name, dir_fd=directory_fd)
            except OSError:
                pass
            return name
        except FileExistsError:
            continue
        except OSError:
            # Fall back to replace on filesystems without hard links.
            os.replace(
                tmp_name,
                name,
                src_dir_fd=directory_fd,
                dst_dir_fd=directory_fd,
            )
            return name
    raise OSError("could not publish a unique history backup file")


def _open_owned_directory(parent_fd: int, name: str) -> int:
    """Open (creating if missing) directory *name* under *parent_fd*, never a symlink."""
    try:
        os.mkdir(name, DIR_MODE, dir_fd=parent_fd)
    except FileExistsError:
        pass
    return os.open(
        name,
        os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
        dir_fd=parent_fd,
    )


def _create_backup_temp_file(directory_fd: int) -> tuple[int, str]:
    """Create an exclusive, owner-only temporary file inside *directory_fd*."""
    for _ in range(100):
        name = f".zrb-history-backup-{os.urandom(8).hex()}.tmp"
        try:
            descriptor = os.open(
                name,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                FILE_MODE,
                dir_fd=directory_fd,
            )
            return descriptor, name
        except FileExistsError:
            continue
    raise OSError("could not create a unique temporary history backup file")


def _get_backup_file_path(
    history_dir: str, conversation_name: str, timestamp: datetime
) -> str:
    """Return a conflict-free, contained timestamped backup path, or ``""``."""
    directory = get_backup_directory(history_dir, conversation_name)
    if not directory:
        return ""
    name = _get_backup_file_name(
        timestamp,
        lambda candidate: os.path.exists(os.path.join(directory, candidate)),
    )
    return _get_contained_backup_path(directory, name)


def _get_contained_backup_path(directory: str, filename: str) -> str:
    """Return *filename* inside *directory*, or ``""`` if it escapes containment."""
    path = os.path.join(directory, filename)
    if not is_path_within(directory, path):
        zrb_print(
            f"Warning: Refusing to write a history backup outside "
            f"{directory}: {path}",
            plain=True,
        )
        return ""
    return path


def _get_backup_file_name(timestamp: datetime, exists: Callable[[str], bool]) -> str:
    """Return an unused ``<timestamp>.json`` filename according to *exists*."""
    ts_str = timestamp.strftime("%Y-%m-%d-%H-%M-%S")
    candidate = f"{ts_str}.json"
    if not exists(candidate):
        return candidate
    for counter in range(1, 1001):
        candidate = f"{ts_str}-{counter}.json"
        if not exists(candidate):
            return candidate
    return f"{ts_str}-{timestamp.strftime('%f')}-{os.urandom(4).hex()}.json"


def _has_directory_entry(directory_fd: int, name: str) -> bool:
    """Whether *name* exists in *directory_fd*; symlinks count as present."""
    try:
        os.lstat(name, dir_fd=directory_fd)
        return True
    except FileNotFoundError:
        return False


def _report_backup_failure(conversation_name: str, error: OSError) -> None:
    zrb_print(
        f"Error: Failed to save history backup for {conversation_name}: {error}",
        plain=True,
    )
