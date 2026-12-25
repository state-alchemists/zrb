"""A chat task's configured hook manager, shared by every web conversation of the task."""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from zrb.llm.capabilities.hook.contracts.types import HookEvent
from zrb.llm.capabilities.hook.manager import HookManager
from zrb.llm.contracts.shared.ambient_state import get_current_chat_session_id
from zrb.llm.orchestration.task.chat.teardown import settle_background_hooks
from zrb.runner.chat.chat_session import ChatSession
from zrb.runner.chat.chat_session_manager import ChatSessionManager
from zrb.runner.chat.chat_session_quiet import fire_session_end
from zrb.runner.chat.chat_session_runner import run_chat_session


def _shared_hooks() -> MagicMock:
    """A shared manager that records whose conversation each event fired for."""
    hooks = MagicMock()
    hooks.fired = []

    async def execute_hooks(event, data, **kwargs):
        hooks.fired.append((event, get_current_chat_session_id()))

    hooks.execute_hooks = AsyncMock(side_effect=execute_hooks)
    hooks.shutdown = AsyncMock()
    return hooks


def _task_with(hook_manager, factories=()):
    task = MagicMock()
    task.async_run = AsyncMock()
    task.hook_manager = hook_manager
    task.hook_factories = list(factories)
    return task


async def _run_one_message(session, task, session_manager) -> None:
    session.input_queue.put_nowait({"message": "hi", "attachments": []})
    loop = asyncio.create_task(run_chat_session(session, task, session_manager))

    async def _finished():
        while session.last_turn_finished_at is None:
            await asyncio.sleep(0.001)

    await asyncio.wait_for(_finished(), timeout=5)
    loop.cancel()
    with pytest.raises(asyncio.CancelledError):
        await loop


def test_a_shared_managers_factories_run_the_first_time_only():
    manager = ChatSessionManager()
    applied = []
    shared = HookManager(search_dirs=[])

    manager.share_hook_manager(shared, [applied.append])
    manager.share_hook_manager(shared, [applied.append])

    assert applied == [shared]


@pytest.mark.asyncio
async def test_every_conversation_of_a_task_uses_its_configured_manager():
    session_manager = ChatSessionManager()
    applied = []
    configured = HookManager(search_dirs=[])
    task = _task_with(configured, [applied.append])
    sessions = [ChatSession(session_id=i, session_name=i) for i in ("web-a", "web-b")]
    for session in sessions:
        session.approval_channel = MagicMock()
        await _run_one_message(session, task, session_manager)

    for session in sessions:
        assert session.hook_manager is configured
        assert session.owns_hook_manager is False
    assert applied == [configured], "the task's factories register once"


@pytest.mark.asyncio
async def test_a_message_ending_does_not_settle_the_shared_managers_hooks():
    """Another conversation's background hooks may still be pending on it."""
    session_manager = ChatSessionManager()
    hooks = _shared_hooks()
    task = _task_with(hooks)
    task.async_run = AsyncMock(
        side_effect=lambda *a, **k: settle_background_hooks(task)
    )
    session = ChatSession(session_id="web-a", session_name="web-a")
    session.approval_channel = MagicMock()

    await _run_one_message(session, task, session_manager)

    task.async_run.assert_awaited_once()
    hooks.shutdown.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_task_without_one_still_gives_each_conversation_its_own():
    session_manager = ChatSessionManager()
    task = _task_with(None)
    session = ChatSession(session_id="web-a", session_name="web-a")
    session.approval_channel = MagicMock()

    await _run_one_message(session, task, session_manager)

    assert isinstance(session.hook_manager, HookManager)
    assert session.owns_hook_manager is True


@pytest.mark.asyncio
async def test_releasing_one_conversation_leaves_the_shared_manager_running():
    hooks = _shared_hooks()
    session = ChatSession(
        session_id="web-a",
        session_name="web-a",
        hook_manager=hooks,
        owns_hook_manager=False,
    )

    await fire_session_end(session)

    assert hooks.fired == [(HookEvent.SESSION_END, "web-a")]
    hooks.shutdown.assert_not_awaited()
    assert session.hook_manager is None, "the end is fired once"


@pytest.mark.asyncio
async def test_server_shutdown_ends_each_conversation_then_drains_the_shared_manager():
    manager = ChatSessionManager()
    hooks = _shared_hooks()
    manager.share_hook_manager(hooks, [])
    for session_id in ("web-a", "web-b"):
        session = await manager.create_session(session_id=session_id)
        session.hook_manager = hooks
        session.owns_hook_manager = False

    await manager.cancel_all_sessions()

    assert sorted(hooks.fired) == [
        (HookEvent.SESSION_END, "web-a"),
        (HookEvent.SESSION_END, "web-b"),
    ]
    hooks.shutdown.assert_awaited_once()
    assert hooks.shutdown.await_args.kwargs["drain"] is True
