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


def _write_hook(tmp_path, thinking) -> None:
    (tmp_path / "h.json").write_text(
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


@pytest.mark.parametrize(
    "spelled, parsed", [("false", False), ("Off", False), ("on", True), ("LOW", "low")]
)
def test_agent_hook_file_thinking_string_reads_like_the_setting(
    manager, tmp_path, spelled, parsed
):
    """A string is parsed as `ZRB_LLM_THINKING` is, so "false" means off."""
    _write_hook(tmp_path, spelled)

    manager.scan(search_dirs=[str(tmp_path)])

    assert manager.registry.get_configs()["h"].config.thinking == parsed


@pytest.mark.parametrize("bad", ["banana", 3])
def test_agent_hook_file_with_unreadable_thinking_is_not_loaded(manager, tmp_path, bad):
    """A value that is neither a bool nor a level fails the load, not every run."""
    _write_hook(tmp_path, bad)

    manager.scan(search_dirs=[str(tmp_path)])

    assert "h" not in manager.registry.get_configs()


def test_hook_file_named_like_a_built_in_does_not_take_its_settings(
    manager, tmp_path, monkeypatch
):
    """Per-hook keys follow the config's own name, which only a built-in sets."""
    from zrb.llm.capabilities.hook.hook_setting import resolve_hook_model

    monkeypatch.setenv("ZRB_LLM_HOOK_MEMORY_REVIEWER_MODEL", "cheap-model")
    (tmp_path / "h.json").write_text(
        json.dumps(
            [
                {
                    "name": "memory-reviewer",
                    "events": ["SessionStart"],
                    "type": "agent",
                    "config": {"system_prompt": "s", "model": "own-model"},
                }
            ]
        )
    )

    manager.scan(search_dirs=[str(tmp_path)])

    config = manager.registry.get_configs()["memory-reviewer"].config
    assert config.name is None
    assert resolve_hook_model(config.name, config.model) == "own-model"
