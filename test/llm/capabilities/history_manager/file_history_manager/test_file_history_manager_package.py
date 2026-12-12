"""The file_history_manager package re-exports the names every caller imports."""

import zrb.llm.capabilities.history_manager.file_history_manager as file_history_manager
from zrb.llm.capabilities.history_manager.file_history_manager.manager import (
    FileHistoryManager,
)
from zrb.llm.capabilities.history_manager.file_history_manager.storage import (
    BACKUP_DIR_NAME,
)


def test_the_package_reexports_the_manager_and_backup_dir():
    assert file_history_manager.FileHistoryManager is FileHistoryManager
    assert file_history_manager.BACKUP_DIR_NAME == BACKUP_DIR_NAME
    assert callable(file_history_manager.default_history_manager)


def test_the_package_names_every_public_member_it_reexports():
    assert set(file_history_manager.__all__) == {
        "BACKUP_DIR_NAME",
        "FileHistoryManager",
        "default_history_manager",
    }
