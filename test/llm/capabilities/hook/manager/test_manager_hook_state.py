"""What the status line is told while a hook holds the turn.

The observer lives on the run's context, not on the manager: one manager can
serve concurrent runs, and an observer stored on it would report one run's
hooks to another run's screen.

Only the outermost chain in a run reports: a nested chain is work the named
hook started, and a background hook's chain outlives the turn.
"""

import pytest

from zrb.llm.capabilities.hook.contracts.interface import HookContext, HookResult
from zrb.llm.capabilities.hook.contracts.schema import AgentHookConfig, HookConfig
from zrb.llm.capabilities.hook.contracts.types import HookEvent, HookType
from zrb.llm.capabilities.hook.manager import HookManager
from zrb.llm.contracts.shared.agent_state import current_hook_state_observer


@pytest.fixture
def observed():
    seen: list[tuple[str, bool]] = []
    token = current_hook_state_observer.set(
        lambda name, running: seen.append((name, running))
    )
    yield seen
    current_hook_state_observer.reset(token)


@pytest.mark.asyncio
async def test_an_awaited_hook_reports_itself_running_and_then_done(observed):
    manager = HookManager(search_dirs=[])

    async def judge(context: HookContext) -> HookResult:
        return HookResult(success=True)

    manager.add_hook(
        judge,
        events=[HookEvent.STOP],
        config=HookConfig(
            name="finish-nudge",
            events=[HookEvent.STOP],
            type=HookType.AGENT,
            config=AgentHookConfig(system_prompt="judge"),
        ),
    )

    await manager.execute_hooks(HookEvent.STOP, {})

    assert observed == [("finish-nudge", True), ("finish-nudge", False)]


@pytest.mark.asyncio
async def test_a_background_hook_reports_nothing(observed):
    """It is spawned and forgotten, so the turn is never held by it — and a
    badge saying otherwise would be the one lie this line could tell."""
    manager = HookManager(search_dirs=[])

    async def reviewer(context: HookContext) -> HookResult:
        return HookResult(success=True)

    manager.add_hook(
        reviewer,
        events=[HookEvent.STOP],
        config=HookConfig(
            name="memory-reviewer",
            events=[HookEvent.STOP],
            type=HookType.AGENT,
            config=AgentHookConfig(system_prompt="reviewer"),
            is_async=True,
        ),
    )

    await manager.execute_hooks(HookEvent.STOP, {})
    await manager.shutdown(grace_seconds=5.0, drain=True)

    assert observed == []


@pytest.mark.asyncio
async def test_a_background_chain_reports_no_nested_hooks(observed):
    """A detached hook inherits the spawning chain's context, so its own tool
    hooks must stay off the status line too."""
    manager = HookManager(search_dirs=[])

    async def reviewer(context: HookContext) -> HookResult:
        await manager.execute_hooks(HookEvent.PRE_TOOL_USE, {})
        return HookResult(success=True)

    async def inner(context: HookContext) -> HookResult:
        return HookResult(success=True)

    manager.add_hook(
        reviewer,
        events=[HookEvent.STOP],
        config=HookConfig(
            name="memory-reviewer",
            events=[HookEvent.STOP],
            type=HookType.AGENT,
            config=AgentHookConfig(system_prompt="reviewer"),
            is_async=True,
        ),
    )
    manager.add_hook(
        inner,
        events=[HookEvent.PRE_TOOL_USE],
        config=HookConfig(
            name="inner",
            events=[HookEvent.PRE_TOOL_USE],
            type=HookType.AGENT,
            config=AgentHookConfig(system_prompt="inner"),
        ),
    )

    await manager.execute_hooks(HookEvent.STOP, {})
    await manager.shutdown(grace_seconds=5.0, drain=True)

    assert observed == []


@pytest.mark.asyncio
async def test_a_nested_chain_does_not_clear_the_outer_hooks_name(observed):
    """An agent hook's tool call starts another chain in the same run. Its
    completion must not take the hook's own name off the line."""
    manager = HookManager(search_dirs=[])

    async def outer(context: HookContext) -> HookResult:
        await manager.execute_hooks(HookEvent.PRE_TOOL_USE, {})
        return HookResult(success=True)

    async def inner(context: HookContext) -> HookResult:
        return HookResult(success=True)

    manager.add_hook(
        outer,
        events=[HookEvent.STOP],
        config=HookConfig(
            name="outer",
            events=[HookEvent.STOP],
            type=HookType.AGENT,
            config=AgentHookConfig(system_prompt="outer"),
        ),
    )
    manager.add_hook(
        inner,
        events=[HookEvent.PRE_TOOL_USE],
        config=HookConfig(
            name="inner",
            events=[HookEvent.PRE_TOOL_USE],
            type=HookType.AGENT,
            config=AgentHookConfig(system_prompt="inner"),
        ),
    )

    await manager.execute_hooks(HookEvent.STOP, {})

    assert observed == [("outer", True), ("outer", False)]


@pytest.mark.asyncio
async def test_a_hook_without_a_config_reports_the_name_it_was_given(observed):
    manager = HookManager(search_dirs=[])

    async def speak_the_reply(context: HookContext) -> HookResult:
        return HookResult(success=True)

    manager.add_hook(speak_the_reply, events=[HookEvent.STOP])

    await manager.execute_hooks(HookEvent.STOP, {})

    assert observed == [("speak_the_reply", True), ("speak_the_reply", False)]


@pytest.mark.asyncio
async def test_the_observer_is_told_the_hook_finished_even_when_it_raises(observed):
    """A hook that throws must not leave its name on the line for good."""
    manager = HookManager(search_dirs=[])

    async def exploding(context: HookContext) -> HookResult:
        raise RuntimeError("judge crashed")

    manager.add_hook(exploding, events=[HookEvent.STOP])

    results = await manager.execute_hooks(HookEvent.STOP, {})

    assert observed == [("exploding", True), ("exploding", False)]
    assert [result.success for result in results] == [False]


@pytest.mark.asyncio
async def test_a_run_that_binds_nothing_reports_to_nobody():
    """A CLI one-shot has no status line; the manager must not need one."""
    manager = HookManager(search_dirs=[])
    ran: list[bool] = []

    async def judge(context: HookContext) -> HookResult:
        ran.append(True)
        return HookResult(success=True)

    manager.add_hook(judge, events=[HookEvent.STOP])

    results = await manager.execute_hooks(HookEvent.STOP, {})

    assert ran == [True]
    assert [result.success for result in results] == [True]
