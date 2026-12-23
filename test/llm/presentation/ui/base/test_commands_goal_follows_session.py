"""The goal follows the session, through `/save` and through an auto-rename.

The goal belongs to the conversation, so any path that changes which session the
UI is in has to carry it — and the badge, which describes that session, has to
change with it. A badge that survives the switch describes a conversation the UI
has left.
"""

import asyncio
from unittest.mock import AsyncMock

import pytest

from zrb.llm.contracts.shared.goal_badge import goal_badge_text
from zrb.llm.contracts.shared.goal_store import goal_manager
from zrb.util.string.name import get_random_name


@pytest.fixture
def goal_store(tmp_path):
    """The goal store under *tmp_path*, so the home one is neither read nor written."""
    saved_dir, saved_goals = goal_manager.goal_dir, goal_manager.goals
    goal_manager.goal_dir, goal_manager.goals = tmp_path / "goals", {}
    yield goal_manager
    goal_manager.goal_dir, goal_manager.goals = saved_dir, saved_goals


def test_save_carries_the_goal_to_the_saved_session(ui, goal_store):
    """The saved copy keeps the conversation, so it keeps its contract."""
    ui.history_manager.load.return_value = ["msg1"]
    ui.snapshot_manager.copy_history = AsyncMock()
    goal_store.create_goal(ui.conversation_session_name, "Ship it", "the tests pass")

    assert ui.handle_save_command("/save my-session") is True

    saved = goal_store.get_goal("my-session")
    assert saved is not None
    assert saved["objective"] == "Ship it"
    assert ui.badges["goal"] == goal_badge_text(saved)


@pytest.mark.asyncio
async def test_the_auto_rename_carries_the_goal(ui, goal_store, monkeypatch):
    """The rename lands after the first turn, so a goal written during that turn
    would otherwise sit under a name nothing reads again."""
    old_name = get_random_name()
    ui.conversation_session_name = old_name
    ui.snapshot_manager.copy_history = AsyncMock()
    goal_store.create_goal(old_name, "Ship it", "the tests pass")
    monkeypatch.setattr(
        "zrb.llm.presentation.ui.base.conversation_commands.should_auto_name",
        lambda _name: True,
    )
    monkeypatch.setattr(
        "zrb.llm.presentation.ui.base.conversation_commands.suggest_slug",
        AsyncMock(return_value="a-topic"),
    )

    ui.schedule_auto_name("hello there")
    await asyncio.gather(*list(ui.background_tasks))

    moved = goal_store.get_goal(f"{old_name}-a-topic")
    assert moved is not None
    assert moved["objective"] == "Ship it"
    assert goal_store.get_goal(old_name) is None, "The old name kept the goal."
    assert ui.badges["goal"] == goal_badge_text(moved)


def test_save_forwards_session_messages_without_changing_the_save(
    ui, goal_store, tmp_path, monkeypatch
):
    """`/save` saves exactly as before; messages other sessions send to the
    old name now reach the saved one (ADR-0091)."""
    from zrb.llm.capabilities.session_message.store import (
        resolve_forward,
    )

    monkeypatch.setenv("ZRB_LLM_SESSION_MESSAGE_DIR", str(tmp_path / "mail"))
    ui.conversation_session_name = "bold-arch-1234-docs"
    ui.history_manager.load.return_value = ["msg1"]
    ui.snapshot_manager.copy_history = AsyncMock()

    assert ui.handle_save_command("/save payment-refactor") is True

    assert ui.conversation_session_name == "payment-refactor"
    assert resolve_forward("bold-arch-1234") == (
        "payment-refactor",
        "payment-refactor",
    )
