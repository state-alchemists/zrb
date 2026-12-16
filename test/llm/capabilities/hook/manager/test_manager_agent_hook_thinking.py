"""A hook file's agent hook can name its own thinking."""

import json
from unittest.mock import MagicMock, patch

import pytest

from zrb.llm.capabilities.hook.manager import HookManager


@pytest.fixture
def manager():
    "Create HookManager for tests."
    mock_cfg = MagicMock()
    mock_cfg.ROOT_GROUP_NAME = "zrb"
    mock_cfg.LLM_PLUGIN_DIRS = []
    mock_cfg.HOOKS_DIRS = []
    with patch("zrb.llm.capabilities.hook.manager.execution.CFG", mock_cfg):
        yield HookManager(search_dirs=[])


@pytest.mark.parametrize("thinking", [False, True, "low"])
def test_agent_hook_file_can_set_thinking(manager, tmp_path, thinking):
    """A hook file names its thinking in the vocabulary of `LLM_THINKING`."""
    f = tmp_path / "h.json"
    f.write_text(
        json.dumps(
            [
                {
                    "name": "h",
                    "events": ["SessionStart"],
                    "type": "agent",
                    "config": {"system_prompt": "s", "thinking": thinking},
                }
            ]
        )
    )

    manager.scan(search_dirs=[str(tmp_path)])

    config = manager.registry.get_configs()["h"].config
    assert config.thinking == thinking


def test_agent_hook_file_without_thinking_leaves_it_unset(manager, tmp_path):
    f = tmp_path / "h.json"
    f.write_text(
        json.dumps(
            [
                {
                    "name": "h",
                    "events": ["SessionStart"],
                    "type": "agent",
                    "config": {"system_prompt": "s"},
                }
            ]
        )
    )

    manager.scan(search_dirs=[str(tmp_path)])

    assert manager.registry.get_configs()["h"].config.thinking is None
