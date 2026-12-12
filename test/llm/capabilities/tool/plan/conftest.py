"""Fixtures the goal tests share: a store under `tmp_path`, and a host with no home."""

import pytest

from zrb.llm.capabilities.tool.goal import goal_manager
from zrb.llm.contracts.shared.ambient_state import set_current_tool_session


@pytest.fixture
def manager(tmp_path):
    """A goal store under *tmp_path*, so the home one is neither read nor written."""
    saved_dir, saved_goals = goal_manager.goal_dir, goal_manager.goals
    goal_manager.goal_dir, goal_manager.goals = tmp_path / "goals", {}
    set_current_tool_session("goal-test")
    yield goal_manager
    set_current_tool_session("default")
    goal_manager.goal_dir, goal_manager.goals = saved_dir, saved_goals


@pytest.fixture
def no_home():
    """A `Path.home` that fails the way a host without one does."""

    def _no_home(*args, **kwargs):
        raise RuntimeError("Could not determine home directory")

    return _no_home
