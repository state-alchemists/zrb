import asyncio
import os
import threading
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from zrb.llm.orchestration.task.chat.task import LLMChatTask


@pytest.mark.asyncio
async def test_interactive_teardown_fires_terminal_session_end():
    """SESSION_END fires once when the interactive chat session tears down
    (Claude-compatible: terminal, not per-turn)."""
    from zrb.llm.capabilities.hook.contracts.interface import HookContext, HookResult
    from zrb.llm.capabilities.hook.contracts.types import HookEvent
    from zrb.llm.capabilities.hook.manager import HookManager

    fired: list[str] = []

    async def record(context: HookContext) -> HookResult:
        fired.append(context.event.value)
        return HookResult()

    manager = HookManager(search_dirs=[])
    manager.add_hook(record, events=[HookEvent.SESSION_END])

    task = LLMChatTask(name="teardown-task")
    task.active_hook_manager = manager

    await task.teardown_interactive_resources()

    assert fired == ["SessionEnd"]


@pytest.mark.asyncio
async def test_interactive_teardown_shuts_down_the_session_hook_manager():
    """Teardown settles the per-run hook manager, not the module singleton."""
    from zrb.llm.capabilities.hook.contracts.types import HookEvent
    from zrb.llm.capabilities.hook.manager import HookManager

    manager = HookManager(search_dirs=[])
    manager.parse_and_register(
        {
            "name": "slow-async",
            "events": ["Stop"],
            "type": "command",
            "async": True,
            "config": {"command": "sleep 5", "shell": True},
        },
        "test",
    )
    await manager.execute_hooks(HookEvent.STOP, {})
    assert manager.has_pending_background_hooks

    task = LLMChatTask(name="teardown-task-bg")
    task.active_hook_manager = manager

    await task.teardown_interactive_resources()

    assert not manager.has_pending_background_hooks


@pytest.mark.asyncio
async def test_a_cancelled_interactive_teardown_still_runs_to_the_end():
    """A Ctrl+C cancelling teardown mid-step still lets every step run."""
    from zrb.llm.contracts.shared.feature_config import FeatureSessions

    closed: list[str] = []
    sessions = FeatureSessions(lambda: "speaker", closed.append)
    sessions.get("default")

    session_end_started = asyncio.Event()
    finish_session_end = asyncio.Event()
    finished: list[str] = []

    async def session_end(*_args: object, **_kwargs: object) -> None:
        session_end_started.set()
        await finish_session_end.wait()
        finished.append("SessionEnd")

    manager = MagicMock()
    manager.execute_hooks = AsyncMock(side_effect=session_end)
    manager.shutdown = AsyncMock(return_value=[])
    task = LLMChatTask(name="teardown-task-cancelled")
    task.active_hook_manager = manager

    with patch(
        "zrb.llm.capabilities.hook.execution.executor.shutdown_hook_executor"
    ) as shutdown_executor:
        teardown = asyncio.create_task(task.teardown_interactive_resources())
        await session_end_started.wait()
        teardown.cancel()
        await asyncio.sleep(0)
        finish_session_end.set()
        with pytest.raises(asyncio.CancelledError):
            await teardown

    assert finished == ["SessionEnd"]
    assert closed == ["speaker"]
    manager.shutdown.assert_awaited_once()
    assert manager.shutdown.await_args.kwargs["drain"] is True
    shutdown_executor.assert_called_once_with(wait=False)


@pytest.mark.asyncio
async def test_a_second_cancel_leaves_the_teardown_where_it_stands():
    """Asking twice is asking to leave now: the drain is cut, not waited out."""
    drain_started = asyncio.Event()
    drain_cut = asyncio.Event()

    async def drain(*_args: object, **_kwargs: object) -> list[str]:
        drain_started.set()
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            drain_cut.set()
            raise
        return []

    manager = MagicMock()
    manager.execute_hooks = AsyncMock(return_value=[])
    manager.shutdown = AsyncMock(side_effect=drain)
    task = LLMChatTask(name="teardown-task-cancelled-twice")
    task.active_hook_manager = manager

    teardown = asyncio.create_task(task.teardown_interactive_resources())
    await drain_started.wait()
    teardown.cancel()
    await asyncio.sleep(0)
    assert not teardown.done()  # the first is held: the quit is still settling
    teardown.cancel()

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(teardown, timeout=1)
    await asyncio.wait_for(drain_cut.wait(), timeout=1)


@pytest.mark.asyncio
async def test_the_quit_does_not_wait_for_an_agent_hooks_own_timeout(monkeypatch):
    """A memory review's timeout is minutes; the person at the prompt gets the budget."""
    import zrb.llm.orchestration.task.chat.teardown as chat_teardown
    from zrb.config.config import CFG
    from zrb.llm.capabilities.hook.contracts.interface import HookContext, HookResult
    from zrb.llm.capabilities.hook.contracts.schema import AgentHookConfig, HookConfig
    from zrb.llm.capabilities.hook.contracts.types import HookEvent, HookType
    from zrb.llm.capabilities.hook.manager import HookManager

    monkeypatch.setattr(CFG, "HOOKS_EXIT_TIMEOUT", 300)
    said: list[str] = []
    monkeypatch.setattr(chat_teardown, "_say", said.append)
    cancelled = asyncio.Event()

    async def review(context: HookContext) -> HookResult:
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return HookResult()

    manager = HookManager(search_dirs=[])
    config = HookConfig(
        name="memory-review-flush",
        events=[HookEvent.SESSION_END],
        type=HookType.AGENT,
        config=AgentHookConfig(system_prompt="", tools=[]),
        is_async=True,
        timeout=180,
    )
    manager.add_hook(review, config.events, config)
    task = LLMChatTask(name="teardown-agent-hook")
    task.active_hook_manager = manager

    started = time.monotonic()
    with patch("zrb.llm.capabilities.hook.execution.executor.shutdown_hook_executor"):
        await task.teardown_interactive_resources()

    # The 300 ms budget, cancel grace included, plus slack for a slow runner:
    # the old 2 s grace added after the drain would land at 2.3 s.
    assert time.monotonic() - started < 1.5
    assert cancelled.is_set()
    assert said == [
        "Finishing memory-review-flush; press Ctrl+C twice to leave now.",
        "Stopped before finishing: memory-review-flush.",
    ]


@pytest.mark.asyncio
async def test_interactive_teardown_without_hook_manager_is_safe():
    """Teardown does not raise when no hook manager was set."""
    task = LLMChatTask(name="teardown-task-none")
    await task.teardown_interactive_resources()


@pytest.mark.asyncio
async def test_a_feature_that_will_not_close_does_not_hold_the_quit(
    monkeypatch, caplog
):
    """Closing speech or dictation can block for good: a wedged audio device
    holds a stream's stop, a model being unloaded holds its backend. The quit
    waits a bounded time, says so, and keeps the loop free for Ctrl+C instead
    of freezing on the close."""
    import zrb.llm.orchestration.task.chat.teardown as chat_teardown
    from zrb.llm.contracts.shared.feature_config import FeatureSessions

    release = threading.Event()

    def block(_value: object) -> None:
        release.wait(5)

    monkeypatch.setattr(chat_teardown, "_FEATURE_CLOSE_SECONDS", 0.2)
    sessions = FeatureSessions(lambda: "speaker", block)
    sessions.get("default")
    task = LLMChatTask(name="teardown-stuck-feature")

    started = time.monotonic()
    try:
        await task.teardown_interactive_resources()
    finally:
        release.set()

    assert time.monotonic() - started < 2.5
    assert "A feature was still closing at exit" in caplog.text


def _register_sleeper(manager, name: str, event: str, *, is_async: bool) -> None:
    manager.parse_and_register(
        {
            "name": name,
            "events": [event],
            "type": "command",
            "async": is_async,
            "config": {"command": "sleep 30", "shell": True},
        },
        "test",
    )


@pytest.mark.asyncio
@pytest.mark.skipif(os.name == "nt", reason="uses POSIX `sleep`")
async def test_a_slow_session_end_hook_is_cancelled_at_the_exit_budget(monkeypatch):
    from zrb.config.config import CFG
    from zrb.llm.capabilities.hook.manager import HookManager

    monkeypatch.setattr(CFG, "HOOKS_EXIT_TIMEOUT", 300)
    manager = HookManager(search_dirs=[])
    _register_sleeper(manager, "slow-session-end", "SessionEnd", is_async=False)
    task = LLMChatTask(name="teardown-slow-session-end")
    task.active_hook_manager = manager

    started = time.monotonic()
    with patch("zrb.llm.capabilities.hook.execution.executor.shutdown_hook_executor"):
        await task.teardown_interactive_resources()

    # Its own timeout is 600 s; the budget, plus the kill, is what it gets.
    assert time.monotonic() - started < 10


@pytest.mark.asyncio
@pytest.mark.skipif(os.name == "nt", reason="uses POSIX `sleep`")
async def test_session_end_and_detached_hooks_share_one_exit_budget(monkeypatch):
    from zrb.config.config import CFG
    from zrb.llm.capabilities.hook.contracts.types import HookEvent
    from zrb.llm.capabilities.hook.manager import HookManager

    monkeypatch.setattr(CFG, "HOOKS_EXIT_TIMEOUT", 300)
    manager = HookManager(search_dirs=[])
    _register_sleeper(manager, "slow-detached", "Stop", is_async=True)
    _register_sleeper(manager, "slow-session-end", "SessionEnd", is_async=False)
    await manager.execute_hooks(HookEvent.STOP, {})
    task = LLMChatTask(name="teardown-shared-budget")
    task.active_hook_manager = manager

    with (
        patch.object(manager, "shutdown", wraps=manager.shutdown) as shutdown,
        patch("zrb.llm.capabilities.hook.execution.executor.shutdown_hook_executor"),
    ):
        await task.teardown_interactive_resources()

    # SessionEnd used the budget up, so the detached hook gets no drain time.
    assert shutdown.await_args.kwargs["drain_seconds"] < 0.3
    assert not manager.has_pending_background_hooks


@pytest.mark.asyncio
async def test_a_repeated_teardown_does_not_fire_session_end_twice():
    """The run's manager is cleared at the end, so a second quit ends nothing.

    A repeated teardown happens: an embedder calls it twice, or a second Ctrl+C
    takes the path again. Firing SESSION_END on a run that has already ended
    would run the session's exit hooks twice.
    """
    from zrb.llm.capabilities.hook.contracts.interface import HookContext, HookResult
    from zrb.llm.capabilities.hook.contracts.types import HookEvent
    from zrb.llm.capabilities.hook.manager import HookManager

    fired: list[str] = []

    async def record(context: HookContext) -> HookResult:
        fired.append(context.event.value)
        return HookResult()

    manager = HookManager(search_dirs=[])
    manager.add_hook(record, events=[HookEvent.SESSION_END])
    task = LLMChatTask(name="teardown-task-twice")
    task.active_hook_manager = manager

    await task.teardown_interactive_resources()
    assert task.active_hook_manager is None
    await task.teardown_interactive_resources()

    assert fired == ["SessionEnd"]


@pytest.mark.asyncio
async def test_interactive_teardown_cancels_live_subagent_continuations():
    """A quit must not leave a sub-agent running turns for a session that is gone."""
    from zrb.llm.contracts.shared.ambient_state import (
        get_current_tool_session,
        get_session_ownership_key,
    )
    from zrb.llm.orchestration.subagent.live_session import (
        live_subagent_session_registry,
    )

    session_key = get_session_ownership_key(get_current_tool_session())
    entry = live_subagent_session_registry.add_session(
        session_key, "agent-x", "researcher", MagicMock(), MagicMock()
    )
    other = live_subagent_session_registry.add_session(
        "another-chat-session", "agent-y", "researcher", MagicMock(), MagicMock()
    )
    entry.active_task = asyncio.ensure_future(asyncio.sleep(60))
    other.active_task = asyncio.ensure_future(asyncio.sleep(60))
    try:
        task = LLMChatTask(name="teardown-task-live-subagent")

        await task.teardown_interactive_resources()
        await asyncio.sleep(0)

        assert live_subagent_session_registry.get(session_key, "agent-x") is None
        # Another chat session's sub-agents outlive this one's exit.
        assert not other.active_task.cancelled()
        assert live_subagent_session_registry.get("another-chat-session", "agent-y")
    finally:
        other.active_task.cancel()
        entry.active_task and entry.active_task.cancel()
        live_subagent_session_registry.clear()


@pytest.mark.asyncio
async def test_a_quit_with_a_memory_review_pending_leaves_its_turns_queued(
    tmp_path, monkeypatch
):
    """The review the quit cuts costs nothing: its turn waits on disk, unclaimed."""
    from pydantic_ai.messages import ModelRequest, UserPromptPart

    from zrb.config.config import CFG
    from zrb.llm.capabilities.hook.builtin.memory_review_queue import open_queue
    from zrb.llm.capabilities.hook.builtin.memory_reviewer import (
        register_memory_reviewer_hook,
    )
    from zrb.llm.capabilities.hook.contracts.types import HookEvent
    from zrb.llm.capabilities.hook.manager import HookManager

    monkeypatch.setattr(CFG, "LLM_MEMORY_DIR", str(tmp_path / "memory"), raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_ENABLED", True, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_REVIEWER_ENABLED", True, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_GIT_ENABLED", False, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_REVIEWER_BATCH_TURNS", 3)
    monkeypatch.setattr(CFG, "HOOKS_EXIT_TIMEOUT", 1000)

    def builder(config, name=""):
        async def reviewer(context):
            await asyncio.sleep(3600)

        return reviewer

    manager = HookManager(search_dirs=[])
    with patch(
        "zrb.llm.capabilities.hook.manager.manager.get_agent_hook_builder",
        return_value=builder,
    ):
        register_memory_reviewer_hook(manager)
    await manager.execute_hooks(
        HookEvent.STOP,
        {
            "turn": [ModelRequest(parts=[UserPromptPart(content="one")])],
            "turn_started_at": "2026-12-25T09:59:00+07:00",
            "turn_ended_at": "2026-12-25T10:00:00+07:00",
            "memory_due": True,
            "nested_run": False,
        },
    )
    # The turn is queued in the background, long before a person types /q.
    while manager.has_pending_background_hooks:
        await asyncio.sleep(0.01)
    task = LLMChatTask(name="teardown-memory-review")
    task.active_hook_manager = manager

    started = time.monotonic()
    with patch("zrb.llm.capabilities.hook.execution.executor.shutdown_hook_executor"):
        await task.teardown_interactive_resources()

    # The 1 s budget, cancel grace included, plus slack for a slow runner: the
    # old 2 s grace added after the drain would land at 3 s. (A budget this
    # size, not 300 ms, so the review is running, not still claiming, at the cut.)
    assert time.monotonic() - started < 1.5
    with open_queue("default") as queue:
        (turn,) = queue.turns
    assert turn.claim is None and turn.attempts == 1


@pytest.mark.asyncio
async def test_a_one_shot_run_still_waits_for_an_agent_hook(monkeypatch):
    """`zrb llm chat "…"` has nobody at a prompt: the review may finish."""
    from zrb.config.config import CFG
    from zrb.llm.capabilities.hook.contracts.interface import HookContext, HookResult
    from zrb.llm.capabilities.hook.contracts.schema import AgentHookConfig, HookConfig
    from zrb.llm.capabilities.hook.contracts.types import HookEvent, HookType
    from zrb.llm.capabilities.hook.manager import HookManager
    from zrb.llm.orchestration.task.chat.teardown import settle_background_hooks

    monkeypatch.setattr(CFG, "HOOKS_EXIT_TIMEOUT", 100)
    finished: list[str] = []

    async def review(context: HookContext) -> HookResult:
        await asyncio.sleep(0.4)
        finished.append("review")
        return HookResult()

    manager = HookManager(search_dirs=[])
    config = HookConfig(
        name="memory-reviewer",
        events=[HookEvent.STOP],
        type=HookType.AGENT,
        config=AgentHookConfig(system_prompt="", tools=[]),
        is_async=True,
        timeout=5,
    )
    manager.add_hook(review, config.events, config)
    await manager.execute_hooks(HookEvent.STOP, {})
    task = LLMChatTask(name="one-shot-review")
    task.active_hook_manager = manager

    await settle_background_hooks(task)

    assert finished == ["review"]
