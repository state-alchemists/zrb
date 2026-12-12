"""File-backed conversation history storage, backups, and retention.

The package is split by job: `manager` owns `FileHistoryManager` (LRU cache,
CRUD, rename, and search), `storage` owns path resolution, containment checks,
and atomic JSON I/O, `backup` owns timestamped backup writes and rotation, and
`retention` owns expired history, orphan backup, and unreferenced archive GC.
This module re-exports every public name callers import from
`zrb.llm.capabilities.history_manager.file_history_manager`.
"""

from zrb.config.config import CFG
from zrb.llm.capabilities.history_manager.file_history_manager.manager import (
    FileHistoryManager,
)
from zrb.llm.capabilities.history_manager.file_history_manager.storage import (
    BACKUP_DIR_NAME,
)


def default_history_manager() -> FileHistoryManager:
    """The file-backed history manager used wherever no explicit one is
    configured."""
    return FileHistoryManager(history_dir=CFG.LLM_HISTORY_DIR)


__all__ = [
    "BACKUP_DIR_NAME",
    "FileHistoryManager",
    "default_history_manager",
]
