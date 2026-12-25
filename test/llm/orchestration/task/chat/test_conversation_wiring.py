"""Tests for `zrb.llm.orchestration.task.chat.conversation_wiring`."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from zrb.llm.capabilities.hook.manager import HookManager
from zrb.llm.orchestration.task.chat.conversation_wiring import (
    ConversationWiring,
    conversation_wiring_scope,
    create_conversation_hook_manager,
    get_conversation_wiring,
    resolve_approval_channels,
    resolve_run_hook_manager,
    resolve_ui_factories,
)
from zrb.llm.orchestration.task.chat.persistence import resolve_history_manager
from zrb.llm.orchestration.task.chat.teardown import settle_background_hooks


def _task():
    task = MagicMock()
    task.ui_factories = ["task_ui"]
    task.approval_channels = ["task_channel"]
    task.history_manager = "task_history"
    task.hook_factories = []
    task.hook_manager = None
    task.active_hook_manager = None
    return task


def _wiring(hook_manager=None):
    return ConversationWiring(
        history_manager="chat_history",
        ui_factories=("chat_ui",),
        approval_channels=("chat_channel",),
        hook_manager=hook_manager or MagicMock(),
    )


def test_a_run_outside_a_conversation_reads_the_tasks_own_fields():
    task = _task()

    assert get_conversation_wiring() is None
    assert resolve_ui_factories(task) == ["task_ui"]
    assert resolve_approval_channels(task) == ["task_channel"]
    assert resolve_history_manager(task) == "task_history"


def test_a_run_inside_a_conversation_reads_its_wiring_and_only_while_bound():
    task = _task()
    wiring = _wiring()

    with conversation_wiring_scope(wiring):
        assert get_conversation_wiring() is wiring
        assert resolve_ui_factories(task) == ["chat_ui"]
        assert resolve_approval_channels(task) == ["chat_channel"]
        assert resolve_history_manager(task) == "chat_history"

    assert get_conversation_wiring() is None
    assert task.ui_factories == ["task_ui"]


def test_a_conversations_hook_manager_runs_each_factory_once():
    applied = []
    task = _task()
    task.hook_factories = [applied.append]

    hook_manager = create_conversation_hook_manager(task)

    assert isinstance(hook_manager, HookManager)
    assert applied == [hook_manager]


def test_a_run_uses_the_conversations_hook_manager_and_leaves_the_task_alone():
    task = _task()
    task.hook_factories = [MagicMock()]
    wiring = _wiring(HookManager(search_dirs=[]))

    with conversation_wiring_scope(wiring):
        hook_manager = resolve_run_hook_manager(task)

    assert hook_manager is wiring.hook_manager
    task.hook_factories[0].assert_not_called()
    assert task.active_hook_manager is None


def test_a_run_outside_a_conversation_builds_and_records_its_hook_manager():
    task = _task()

    hook_manager = resolve_run_hook_manager(task)

    assert isinstance(hook_manager, HookManager)
    assert task.active_hook_manager is hook_manager


@pytest.mark.asyncio
async def test_settling_a_conversations_run_drains_its_own_hook_manager():
    task = _task()
    task.active_hook_manager = MagicMock()
    task.active_hook_manager.shutdown = AsyncMock()
    conversation_hooks = MagicMock()
    conversation_hooks.shutdown = AsyncMock()

    with conversation_wiring_scope(_wiring(conversation_hooks)):
        await settle_background_hooks(task)

    conversation_hooks.shutdown.assert_awaited_once()
    task.active_hook_manager.shutdown.assert_not_awaited()


@pytest.mark.asyncio
async def test_settling_a_run_leaves_a_hook_manager_it_shares_alone():
    task = _task()
    task.active_hook_manager = MagicMock()
    task.active_hook_manager.shutdown = AsyncMock()
    shared_hooks = MagicMock()
    shared_hooks.shutdown = AsyncMock()
    wiring = ConversationWiring(
        history_manager="chat_history",
        ui_factories=("chat_ui",),
        approval_channels=("chat_channel",),
        hook_manager=shared_hooks,
        owns_hook_manager=False,
    )

    with conversation_wiring_scope(wiring):
        await settle_background_hooks(task)

    shared_hooks.shutdown.assert_not_awaited()
    task.active_hook_manager.shutdown.assert_not_awaited()
