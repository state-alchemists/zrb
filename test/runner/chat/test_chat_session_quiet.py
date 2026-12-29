"""A web conversation's memory review: reviewed when it goes quiet and when it ends.

Driven through real `HookManager`s with a stub standing in for the reviewer's
agent, so registration, matchers and background dispatch are what a chat uses.
Time is the `now` the quiet rule is handed, never the clock.
"""

import asyncio
import re
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pydantic_ai.messages import ModelRequest, UserPromptPart

from zrb.config.config import CFG
from zrb.llm.capabilities.hook.builtin.memory_reviewer import (
    register_memory_reviewer_hook,
)
from zrb.llm.capabilities.hook.contracts.interface import HookContext, HookResult
from zrb.llm.capabilities.hook.contracts.types import HookEvent
from zrb.llm.capabilities.hook.manager import HookManager
from zrb.llm.contracts.memory import paths
from zrb.llm.contracts.shared.ambient_state import (
    current_chat_session_id,
    get_session_ownership_key,
)
from zrb.llm.orchestration.task.chat.conversation_wiring import get_conversation_wiring
from zrb.runner.chat.chat_session import ChatSession
from zrb.runner.chat.chat_session_manager import ChatSessionManager
from zrb.runner.chat.chat_session_quiet import (
    fire_session_end,
    fire_session_idle,
    is_session_quiet,
    mark_turn_finished,
)
from zrb.runner.chat.chat_session_runner import run_chat_session
from zrb.util.contextvar_scope import scoped

DELAY_MINUTES = 15


@pytest.fixture(autouse=True)
def _memory_on(tmp_path, monkeypatch):
    monkeypatch.setattr(CFG, "LLM_MEMORY_DIR", str(tmp_path / "memory"), raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_ENABLED", True, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_REVIEWER_ENABLED", True, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_GIT_ENABLED", False, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_REVIEWER_BATCH_TURNS", 3)
    monkeypatch.setattr(CFG, "LLM_IDLE_COMPACTION_DELAY_MINUTES", DELAY_MINUTES)
    paths.ensure_store()


class Reviews:
    """The reviewer's stand-in: what each run read and whose conversation it ran for."""

    def __init__(self) -> None:
        self.runs: list[tuple[str, list[str]]] = []

    def texts_for(self, key: str) -> list[list[str]]:
        return [texts for owner, texts in self.runs if owner == key]


@pytest.fixture
def reviews():
    return Reviews()


def _manager(reviews: Reviews) -> HookManager:
    def builder(config, name: str = ""):
        async def reviewer(context: HookContext) -> HookResult:
            data = context.event_data
            receipts = data.get("receipts")
            if receipts:
                texts = re.findall(r"^- user: (.*)$", "\n".join(receipts), re.M)
            else:
                turns = data.get("turns") or [data["turn"]]
                texts = [turn[0].parts[0].content for turn in turns]
            reviews.runs.append((get_session_ownership_key(), texts))
            return HookResult()

        return reviewer

    manager = HookManager(search_dirs=[])
    with patch(
        "zrb.llm.capabilities.hook.manager.manager.get_agent_hook_builder",
        return_value=builder,
    ):
        register_memory_reviewer_hook(manager)
    return manager


async def _finish_turn(session: ChatSession, text: str, now: float = 0.0) -> None:
    """What a web message does: its `Stop` under the session's id, then its end."""
    payload = {
        "turn": [ModelRequest(parts=[UserPromptPart(content=text)])],
        "turn_started_at": "2026-12-25T09:59:00+07:00",
        "turn_ended_at": "2026-12-25T10:00:00+07:00",
        "memory_due": True,
        "nested_run": False,
    }
    assert session.hook_manager is not None
    with scoped(current_chat_session_id, session.session_id):
        await session.hook_manager.execute_hooks(HookEvent.STOP, payload)
    await session.hook_manager.shutdown(drain=True)
    mark_turn_finished(session, now)


def _session(session_id: str, manager: HookManager) -> ChatSession:
    return ChatSession(
        session_id=session_id, session_name=session_id, hook_manager=manager
    )


async def _drain(session: ChatSession) -> None:
    assert session.hook_manager is not None
    await session.hook_manager.shutdown(drain=True)


# ---- the quiet spell ---------------------------------------------------------


def test_a_session_is_quiet_only_after_the_delay():
    session = _session("a", HookManager(search_dirs=[]))
    assert not is_session_quiet(session, 10_000.0), "no message yet, nothing to flush"

    mark_turn_finished(session, 100.0)
    assert not is_session_quiet(session, 100.0 + DELAY_MINUTES * 60 - 1)
    assert is_session_quiet(session, 100.0 + DELAY_MINUTES * 60)


def test_a_zero_delay_turns_the_quiet_spell_off(monkeypatch):
    monkeypatch.setattr(CFG, "LLM_IDLE_COMPACTION_DELAY_MINUTES", 0)
    session = _session("a", HookManager(search_dirs=[]))
    mark_turn_finished(session, 0.0)
    assert not is_session_quiet(session, 1_000_000.0)


@pytest.mark.asyncio
async def test_one_pending_turn_is_reviewed_once_the_session_goes_quiet(reviews):
    session = _session("web-a", _manager(reviews))
    await _finish_turn(session, "only turn")
    assert reviews.runs == [], "one turn of a batch of three waits"

    assert is_session_quiet(session, DELAY_MINUTES * 60)
    await fire_session_idle(session)
    await _drain(session)

    # Reviewed under its own conversation's key, not "default".
    assert reviews.runs == [("web-a", ["only turn"])]


@pytest.mark.asyncio
async def test_idle_fires_once_per_quiet_spell(reviews):
    session = _session("web-a", _manager(reviews))
    await _finish_turn(session, "one")
    await fire_session_idle(session)
    assert not is_session_quiet(session, 10 * DELAY_MINUTES * 60)

    await _finish_turn(session, "two", now=2_000.0)
    assert is_session_quiet(session, 2_000.0 + DELAY_MINUTES * 60)


@pytest.mark.asyncio
async def test_a_quiet_conversation_does_not_flush_another(reviews):
    """Two conversations on one manager: each flush reads only its own queue."""
    shared = _manager(reviews)
    a, b = _session("web-a", shared), _session("web-b", shared)
    await _finish_turn(a, "a's turn")
    await _finish_turn(b, "b's turn")

    await fire_session_idle(a)
    await _drain(a)
    assert reviews.runs == [("web-a", ["a's turn"])]

    await fire_session_idle(b)
    await _drain(b)
    assert reviews.texts_for("web-b") == [["b's turn"]]
    assert reviews.texts_for("web-a") == [["a's turn"]]


# ---- the end -----------------------------------------------------------------


@pytest.mark.asyncio
async def test_ending_a_session_reviews_what_it_was_holding_under_its_own_id(reviews):
    session = _session("web-a", _manager(reviews))
    await _finish_turn(session, "one")
    await _finish_turn(session, "two")

    await fire_session_end(session)

    assert reviews.runs == [("web-a", ["one", "two"])]
    assert session.hook_manager is None, "the end is fired once"
    await fire_session_end(session)
    assert len(reviews.runs) == 1


@pytest.mark.asyncio
async def test_server_shutdown_reviews_every_conversation_under_its_own_key(reviews):
    manager = ChatSessionManager()
    a = await manager.create_session(session_id="web-a")
    b = await manager.create_session(session_id="web-b")
    a.hook_manager, b.hook_manager = _manager(reviews), _manager(reviews)
    await _finish_turn(a, "a's turn")
    await _finish_turn(b, "b's turn")

    await manager.cancel_all_sessions()

    assert reviews.texts_for("web-a") == [["a's turn"]]
    assert reviews.texts_for("web-b") == [["b's turn"]]
    assert len(reviews.runs) == 2


@pytest.mark.asyncio
async def test_a_failing_session_end_does_not_spare_the_cleanup(reviews):
    manager = ChatSessionManager()
    session = await manager.create_session(session_id="web-a")
    session.hook_manager = MagicMock()
    session.hook_manager.execute_hooks = AsyncMock(side_effect=RuntimeError("boom"))
    session.hook_manager.shutdown = AsyncMock()

    assert await manager.remove_session("web-a") is True
    await manager.settle_session_ends()


class _FakeClock:
    """A monotonic clock that only moves when a fake hook "takes" time."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


async def _release_after_firing_took(monkeypatch, seconds: float) -> MagicMock:
    """Release a session whose SessionEnd hooks take *seconds* of a 10 s budget."""
    clock = _FakeClock()
    monkeypatch.setattr("zrb.runner.chat.chat_session_quiet.time.monotonic", clock)
    monkeypatch.setattr(CFG, "HOOKS_EXIT_TIMEOUT", 10_000)

    async def _fire(*_args, **_kwargs):
        clock.now += seconds

    hooks = MagicMock()
    hooks.execute_hooks = _fire
    hooks.shutdown = AsyncMock()
    session = ChatSession(session_id="web-a", session_name="web-a")
    session.hook_manager = hooks

    await fire_session_end(session)
    return hooks


@pytest.mark.asyncio
async def test_session_end_drains_only_what_is_left_of_one_budget(monkeypatch):
    hooks = await _release_after_firing_took(monkeypatch, 4)

    hooks.shutdown.assert_awaited_once()
    kwargs = hooks.shutdown.await_args.kwargs
    assert kwargs["drain"] is True
    assert kwargs["drain_seconds"] == pytest.approx(6)


@pytest.mark.asyncio
async def test_session_end_skips_the_drain_when_the_budget_is_spent(monkeypatch):
    hooks = await _release_after_firing_took(monkeypatch, 10)

    hooks.shutdown.assert_awaited_once_with()


def _slow_flush_session(release: asyncio.Event):
    """A session whose SessionEnd flush stays pending until *release* is set."""
    hooks = MagicMock()

    async def _fire(*_args, **_kwargs):
        await release.wait()

    hooks.execute_hooks = _fire
    hooks.shutdown = AsyncMock()
    return hooks


@pytest.mark.asyncio
async def test_removing_a_session_does_not_wait_for_its_flush():
    manager = ChatSessionManager()
    release = asyncio.Event()
    session = await manager.create_session(session_id="web-a")
    hooks = _slow_flush_session(release)
    session.hook_manager = hooks

    assert await asyncio.wait_for(manager.remove_session("web-a"), timeout=1) is True
    hooks.shutdown.assert_not_awaited()

    release.set()
    await manager.settle_session_ends()
    hooks.shutdown.assert_awaited_once()


@pytest.mark.asyncio
async def test_server_shutdown_waits_for_pending_flushes():
    manager = ChatSessionManager()
    release = asyncio.Event()
    removed = await manager.create_session(session_id="web-a")
    removed_hooks = _slow_flush_session(release)
    removed.hook_manager = removed_hooks
    await manager.remove_session("web-a")
    live = await manager.create_session(session_id="web-b")
    live_hooks = _slow_flush_session(release)
    live.hook_manager = live_hooks

    stopping = asyncio.ensure_future(manager.cancel_all_sessions())
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert not stopping.done(), "the shutdown waits for the reviews"

    release.set()
    await asyncio.wait_for(stopping, timeout=1)
    removed_hooks.shutdown.assert_awaited_once()
    live_hooks.shutdown.assert_awaited_once()


# ---- the loop and the message --------------------------------------------------


@pytest.fixture
def runner_deps():
    session = ChatSession(session_id="web-a", session_name="web-a")
    session.approval_channel = MagicMock()
    llm_chat_task = MagicMock()
    llm_chat_task.async_run = AsyncMock()
    llm_chat_task.hook_factories = ["factory"]
    llm_chat_task.hook_manager = None
    llm_chat_task.active_hook_manager = None
    llm_chat_task.set_hook_factories.side_effect = lambda factories: setattr(
        llm_chat_task, "hook_factories", list(factories)
    )
    session_manager = MagicMock()
    session_manager.history_manager = "hm"
    session_manager.broadcast = AsyncMock()
    session_manager.set_processing = MagicMock()
    return session, llm_chat_task, session_manager


async def _wait_for(predicate, timeout=5):
    async def _poll():
        while not predicate():
            await asyncio.sleep(0.001)

    await asyncio.wait_for(_poll(), timeout=timeout)


async def _stop(task: asyncio.Task) -> None:
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.asyncio
async def test_the_first_message_gives_the_session_its_hook_manager(runner_deps):
    session, llm_chat_task, session_manager = runner_deps
    applied: list = []
    llm_chat_task.hook_factories = [applied.append]
    seen: list = []

    async def run(*args, **kwargs):
        seen.append(get_conversation_wiring().hook_manager)

    llm_chat_task.async_run.side_effect = run
    for text in ("one", "two"):
        session.input_queue.put_nowait({"message": text, "attachments": []})
    task = asyncio.create_task(
        run_chat_session(session, llm_chat_task, session_manager)
    )
    await _wait_for(lambda: llm_chat_task.async_run.call_count == 2)
    await _wait_for(lambda: session.last_turn_finished_at is not None)
    await _stop(task)

    # One manager for the conversation, built before its first message, with
    # the task's factories run on it once; the shared task is not touched.
    assert isinstance(session.hook_manager, HookManager)
    assert seen == [session.hook_manager, session.hook_manager]
    assert applied == [session.hook_manager]
    llm_chat_task.set_hook_factories.assert_not_called()
    assert llm_chat_task.hook_manager is None


@pytest.mark.asyncio
async def test_a_session_never_takes_the_shared_tasks_active_manager(runner_deps):
    session, llm_chat_task, session_manager = runner_deps
    llm_chat_task.hook_factories = []
    another = HookManager(search_dirs=[])
    llm_chat_task.active_hook_manager = another
    session.input_queue.put_nowait({"message": "hi", "attachments": []})
    task = asyncio.create_task(
        run_chat_session(session, llm_chat_task, session_manager)
    )
    await _wait_for(lambda: llm_chat_task.async_run.called)
    await _wait_for(lambda: session.last_turn_finished_at is not None)
    await _stop(task)

    assert session.hook_manager is not None
    assert session.hook_manager is not another
    assert llm_chat_task.active_hook_manager is another


@pytest.mark.asyncio
async def test_the_session_loop_fires_idle_once_when_the_conversation_is_quiet(
    runner_deps,
):
    session, llm_chat_task, session_manager = runner_deps
    session.hook_manager = MagicMock()
    session.hook_manager.execute_hooks = AsyncMock()
    # Finished long enough ago, by the clock the loop reads.
    session.last_turn_finished_at = 1_000.0
    with patch("zrb.runner.chat.chat_session_runner.time") as fake_time:
        fake_time.monotonic.return_value = session.last_turn_finished_at + (
            DELAY_MINUTES * 60 + 1
        )
        with patch("zrb.runner.chat.chat_session_runner.CFG") as cfg:
            cfg.LLM_INPUT_QUEUE_TIMEOUT = 5
            cfg.LLM_IDLE_COMPACTION_DELAY_MINUTES = DELAY_MINUTES
            cfg.LOGGER = MagicMock()
            task = asyncio.create_task(
                run_chat_session(session, llm_chat_task, session_manager)
            )
            await _wait_for(lambda: session.hook_manager.execute_hooks.called)
            await asyncio.sleep(0.05)
            await _stop(task)

    session.hook_manager.execute_hooks.assert_awaited_once()
    assert session.hook_manager.execute_hooks.await_args.args[0] is HookEvent.IDLE
