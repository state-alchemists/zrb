"""Tests for `zrb.llm.orchestration.task.chat.persistence`."""

from unittest.mock import MagicMock

from zrb.attr.tpl import Tpl
from zrb.llm.capabilities.history_manager.file_history_manager import FileHistoryManager
from zrb.llm.orchestration.task.chat.persistence import (
    create_session_history_config,
    resolve_history_manager,
)
from zrb.llm.orchestration.task.history_config import HistoryConfig


def test_resolve_history_manager_keeps_the_tasks_manager():
    """A task holding a manager hands that exact manager on."""
    manager = MagicMock()
    task = MagicMock()
    task.history_manager = manager

    assert resolve_history_manager(task) is manager


def test_resolve_history_manager_defaults_to_the_file_store():
    """A task that configured no manager gets the file-backed one."""
    task = MagicMock()
    task.history_manager = None

    assert isinstance(resolve_history_manager(task), FileHistoryManager)


def test_build_session_history_config_names_the_live_session():
    """The run's manager is used, and the name stays a per-request template."""
    manager = MagicMock()
    task = MagicMock()
    task.history_config = HistoryConfig()

    config = create_session_history_config(task, manager)

    assert config.history_manager is manager
    assert isinstance(config.conversation_name, Tpl)
