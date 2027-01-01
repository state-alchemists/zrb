"""Deleting what the store keeps only for a while: old log days and receipts."""

from __future__ import annotations

import os
from collections.abc import Callable
from datetime import date, timedelta

from zrb.config.config import CFG
from zrb.llm.contracts.memory import paths, store
from zrb.llm.contracts.memory.receipt import SessionReceipt
from zrb.llm.contracts.memory.schedule import parse_iso_date
from zrb.util.file_lock import FileLockTimeout


def prune_logs() -> list[str]:
    """Delete log days past `LLM_MEMORY_LOG_RETENTION_DAYS`; return what went.

    Only `log/` is pruned. The diary is what the log was for, so a store that
    kept only the diary is still a store with a past.
    """
    days = CFG.LLM_MEMORY_LOG_RETENTION_DAYS
    if days <= 0:
        return []
    oldest = date.today() - timedelta(days=days)
    return _remove_files(paths.log_dir(), lambda path: _is_old_log_day(path, oldest))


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
    directory = paths.sessions_dir()
    if not os.path.isdir(directory):
        return []
    try:
        with store.locked():
            return _remove_files(
                directory, lambda path: _is_prunable_receipt(path, oldest)
            )
    except (FileLockTimeout, OSError):
        return []


def _remove_files(directory: str, is_removable: Callable[[str], bool]) -> list[str]:
    """Remove each ``.md`` file in *directory* that *is_removable*; return names."""
    try:
        names = sorted(os.listdir(directory))
    except OSError:
        return []
    removed: list[str] = []
    for name in names:
        if not name.endswith(".md"):
            continue
        path = os.path.join(directory, name)
        if not is_removable(path):
            continue
        try:
            os.remove(path)
        except OSError:
            continue
        removed.append(name)
    return removed


def _is_old_log_day(path: str, oldest: date) -> bool:
    day = parse_iso_date(os.path.basename(path).removesuffix(".md"))
    return day is not None and day < oldest


def _is_prunable_receipt(path: str, oldest: date) -> bool:
    text = store.read_document_strict(path)
    receipt = SessionReceipt.from_markdown(text) if text is not None else None
    if receipt is None or receipt.is_pending:
        return False
    when = parse_iso_date(receipt.date or "")
    return when is not None and when < oldest
