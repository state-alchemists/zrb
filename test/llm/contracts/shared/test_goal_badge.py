"""The goal's status badge: what a session shows while a contract is open.

The badge is a mirror of the store, refreshed wherever a goal changes, so these
tests drive the refresh itself and then the one path that must not be forgotten —
a goal written by the tool the model actually calls.
"""

import pytest

from zrb.llm.capabilities.tool.goal import create_create_goal_tool
from zrb.llm.contracts.shared.agent_state import current_ui
from zrb.llm.contracts.shared.ambient_state import set_current_tool_session
from zrb.llm.contracts.shared.goal_badge import GOAL_BADGE_KEY, refresh_goal_badge
from zrb.llm.contracts.shared.goal_store import goal_manager

SESSION = "goal-test"


@pytest.fixture
def store(tmp_path):
    """A goal store under *tmp_path*, with the session this file reads."""
    saved_dir, saved_goals = goal_manager.goal_dir, goal_manager.goals
    goal_manager.goal_dir, goal_manager.goals = tmp_path / "goals", {}
    set_current_tool_session(SESSION)
    yield goal_manager
    set_current_tool_session("default")
    goal_manager.goal_dir, goal_manager.goals = saved_dir, saved_goals


class _FakeDisplay:
    """Records the badges a UI was asked to show, keeping the last per key."""

    def __init__(self) -> None:
        self.badges: dict[str, str | None] = {}

    def set_status_badge(self, key: str, text: str | None) -> None:
        self.badges[key] = text


class _FakeUI:
    def __init__(self) -> None:
        self.display = _FakeDisplay()


def _badge(ui: _FakeUI) -> str | None:
    return ui.display.badges[GOAL_BADGE_KEY]


def test_no_goal_leaves_no_badge(store):
    ui = _FakeUI()

    refresh_goal_badge(ui=ui, manager=store)

    assert _badge(ui) is None


def test_an_open_goal_shows_the_round_in_play(store):
    store.create_goal(SESSION, "Ship it", "the test passes", 3)
    ui = _FakeUI()

    refresh_goal_badge(ui=ui, manager=store)

    assert _badge(ui) == "🎯 1/3"


def test_a_charged_round_moves_the_badge(store):
    store.create_goal(SESSION, "Ship it", "the test passes", 3)
    store.increment_rounds(SESSION, "turn-1")
    ui = _FakeUI()

    refresh_goal_badge(ui=ui, manager=store)

    assert _badge(ui) == "🎯 2/3"


def test_a_blocked_goal_says_blocked(store):
    store.create_goal(SESSION, "Ship it", "the test passes")
    store.update_goal(SESSION, "blocked", "the token expired")
    ui = _FakeUI()

    refresh_goal_badge(ui=ui, manager=store)

    assert _badge(ui) == "🎯 blocked"


def test_a_finished_goal_clears_the_badge(store):
    """The badge is state a session is *in*; a met contract is not one."""
    store.create_goal(SESSION, "Ship it", "the test passes")
    ui = _FakeUI()
    refresh_goal_badge(ui=ui, manager=store)
    store.update_goal(SESSION, "complete")

    refresh_goal_badge(ui=ui, manager=store)

    assert _badge(ui) is None


def test_no_ui_is_a_no_op(store):
    """A headless run has no status bar, and every caller calls this anyway."""
    refresh_goal_badge(SESSION, manager=store)


@pytest.mark.asyncio
async def test_creating_a_goal_with_the_tool_sets_the_badge(store):
    """The refresh has to sit on the path the model takes, not beside it."""
    ui = _FakeUI()
    token = current_ui.set(ui)
    try:
        tool = create_create_goal_tool(store)
        await tool(objective="Ship it", done_when="the test passes")
    finally:
        current_ui.reset(token)

    assert _badge(ui) == "🎯 1/3"
