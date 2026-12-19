"""Retention pruning for expired histories, orphan backups, and unreferenced archives."""

import os
import shutil
import time
from collections.abc import Collection

from zrb.config.config import CFG
from zrb.context.any_context import zrb_print
from zrb.llm.capabilities.history_manager.archive_layout import (
    ARCHIVE_DIR_NAME,
    TOOL_RESULTS_DIR_SUFFIX,
    archive_lock_path,
    archive_names_in,
    tool_results_names_in,
)
from zrb.llm.capabilities.history_manager.file_history_manager.backup import (
    delete_conversation_backups,
)
from zrb.llm.capabilities.history_manager.file_history_manager.storage import (
    get_conversation_file_path,
    get_newest_mtime,
    is_file_older_than,
    list_backup_directories,
)
from zrb.llm.contracts.util.subagent_session_naming import (
    parse_delegated_session,
    subagent_history_directories,
)
from zrb.util.string.name import has_random_name_prefix, safe_segment
from zrb.util.todo.duration import parse_duration

_REFERENCE_SCAN_CHUNK_CHARS = 65536
_REFERENCE_SCAN_OVERLAP_CHARS = 512


def prune_expired_histories(
    history_dir: str, current: str, dirty: Collection[str]
) -> None:
    """Prune expired auto-named root histories; never fail the triggering save."""
    try:
        retention = parse_duration(
            CFG.LLM_HISTORY_RETENTION or "",
            f"{CFG.ENV_PREFIX}_LLM_HISTORY_RETENTION",
        )
    except ValueError as e:
        zrb_print(f"Error: Skipping history retention: {e}", plain=True)
        return
    if retention <= 0:
        return
    cutoff = time.time() - retention
    protected = {safe_segment(current), *map(safe_segment, dirty)}
    if not _is_pruning_conversations_complete(history_dir, cutoff, protected):
        return
    _delete_orphan_backups(history_dir, cutoff, protected)
    _delete_unreferenced_artifacts(history_dir, cutoff, protected)


def _is_pruning_conversations_complete(
    history_dir: str, cutoff: float, protected: set[str]
) -> bool:
    """Delete expired auto-named root files; return whether *history_dir* was readable."""
    try:
        entries = list(os.scandir(history_dir))
    except OSError:
        return False
    for entry in entries:
        if not entry.name.endswith(".json"):
            continue
        base = entry.name[: -len(".json")]
        if not _is_prunable_auto_named(base, protected):
            continue
        try:
            if entry.is_file() and entry.stat().st_mtime < cutoff:
                os.remove(entry.path)
                delete_conversation_backups(history_dir, base)
        except OSError:
            continue
    return True


def _delete_orphan_backups(
    history_dir: str, cutoff: float, protected: set[str]
) -> None:
    """Delete stale auto-named backup sets whose live transcript is gone.

    User-named sets and delegated transcripts are skipped; the newest backup
    inside the directory decides its age.
    """
    for directory in list_backup_directories(history_dir):
        name = os.path.basename(directory)
        if not _is_prunable_auto_named(name, protected):
            continue
        if os.path.exists(get_conversation_file_path(history_dir, name)):
            continue
        if get_newest_mtime(directory) >= cutoff:
            continue
        shutil.rmtree(directory, ignore_errors=True)


def _delete_unreferenced_artifacts(
    history_dir: str, cutoff: float, live_keys: set[str]
) -> None:
    """Delete old archives and tool-result directories that no transcript names.

    Both absence of any pointer across live transcripts, sub-agent transcripts,
    and backups and age beyond *cutoff* are required; every key in *live_keys*
    is kept so pending saves never lose their artifacts.
    """
    archives_dir = os.path.join(history_dir, ARCHIVE_DIR_NAME)
    try:
        names = os.listdir(archives_dir)
    except OSError:
        return
    archives = [n for n in names if n.endswith(".md") and not n.startswith(".")]
    tool_result_dirs = [
        n
        for n in names
        if n.endswith(TOOL_RESULTS_DIR_SUFFIX) and not n.startswith(".")
    ]
    if not archives and not tool_result_dirs:
        return
    referenced_archives, referenced_tool_results = _collect_referenced_artifacts(
        history_dir
    )
    _delete_unreferenced_archives(
        archives_dir, archives, referenced_archives, live_keys, cutoff
    )
    _delete_unreferenced_tool_results(
        archives_dir, tool_result_dirs, referenced_tool_results, live_keys, cutoff
    )


def _delete_unreferenced_archives(
    archives_dir: str,
    archives: list[str],
    referenced: set[str],
    live_keys: set[str],
    cutoff: float,
) -> None:
    """Delete unreferenced archive files and their lock sidecars past *cutoff*."""
    keep = {f"{key}.md" for key in live_keys}
    for name in archives:
        if name in referenced or name in keep:
            continue
        path = os.path.join(archives_dir, name)
        if not is_file_older_than(path, cutoff):
            continue
        try:
            os.remove(path)
        except OSError:
            continue
        try:
            os.remove(archive_lock_path(path))
        except OSError:
            pass


def _delete_unreferenced_tool_results(
    archives_dir: str,
    names: list[str],
    referenced: set[str],
    live_keys: set[str],
    cutoff: float,
) -> None:
    """Delete unreferenced tool-result directories whose newest child is past *cutoff*."""
    for name in names:
        key = name[: -len(TOOL_RESULTS_DIR_SUFFIX)]
        if name in referenced or key in live_keys:
            continue
        path = os.path.join(archives_dir, name)
        if get_newest_mtime(path) >= cutoff:
            continue
        shutil.rmtree(path, ignore_errors=True)


def _collect_referenced_artifacts(history_dir: str) -> tuple[set[str], set[str]]:
    """Collect archive and tool-result names referenced by any transcript or backup."""
    archives: set[str] = set()
    tool_results: set[str] = set()
    directories = subagent_history_directories(history_dir)
    directories.extend(list_backup_directories(history_dir))
    for directory in directories:
        found_archives, found_tool_results = _collect_references_in_directory(directory)
        archives.update(found_archives)
        tool_results.update(found_tool_results)
    return archives, tool_results


def _collect_references_in_directory(directory: str) -> tuple[set[str], set[str]]:
    """Scan ``.json`` files directly in *directory* for archive and tool-result pointers."""
    archives: set[str] = set()
    tool_results: set[str] = set()
    try:
        entries = list(os.scandir(directory))
    except OSError:
        return archives, tool_results
    for entry in entries:
        if not entry.name.endswith(".json"):
            continue
        try:
            if not entry.is_file():
                continue
            _scan_file_references(entry.path, archives, tool_results)
        except OSError:
            continue
    return archives, tool_results


def _scan_file_references(
    path: str, archives: set[str], tool_results: set[str]
) -> None:
    """Stream *path* in overlapping chunks to collect archive and tool-result pointers."""
    tail = ""
    with open(path, encoding="utf-8", errors="ignore") as stream:
        while True:
            chunk = stream.read(_REFERENCE_SCAN_CHUNK_CHARS)
            if not chunk:
                break
            window = tail + chunk
            archives.update(archive_names_in(window))
            tool_results.update(tool_results_names_in(window))
            tail = window[-_REFERENCE_SCAN_OVERLAP_CHARS:]


def _is_prunable_auto_named(name: str, protected: set[str]) -> bool:
    """Whether *name* is an unprotected, non-delegated, auto-named conversation."""
    return (
        has_random_name_prefix(name)
        and parse_delegated_session(name) is None
        and name not in protected
    )
