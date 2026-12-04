"""What the status line is told while a hook holds the turn.

Only awaited hooks report: a background hook is spawned and forgotten, so a
badge for it would describe work the turn has already moved past.
"""

import pytest

from zrb.llm.capabilities.hook.contracts.interface import HookContext, HookResult
from zrb.llm.capabilities.hook.contracts.schema import AgentHookConfig, HookConfig
from zrb.llm.capabilities.hook.contracts.types import HookEvent, HookType
from zrb.llm.capabilities.hook.manager import HookManager


@pytest.mark.asyncio
async def test_an_awaited_hook_reports_itself_running_and_then_done():
    manager = HookManager(search_dirs=[])
    seen: list[tuple[str, bool]] = []
    manager.hook_state_observer = lambda name, running: seen.append((name, running))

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

    assert seen == [("finish-nudge", True), ("finish-nudge", False)]


@pytest.mark.asyncio
async def test_a_background_hook_reports_nothing():
    """It is spawned and forgotten, so the turn is never held by it — and a
    badge saying otherwise would be the one lie this line could tell."""
    manager = HookManager(search_dirs=[])
    seen: list[tuple[str, bool]] = []
    manager.hook_state_observer = lambda name, running: seen.append((name, running))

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

    assert seen == []


@pytest.mark.asyncio
async def test_a_hook_without_a_config_reports_the_name_it_was_given():
    manager = HookManager(search_dirs=[])
    seen: list[tuple[str, bool]] = []
    manager.hook_state_observer = lambda name, running: seen.append((name, running))

    async def speak_the_reply(context: HookContext) -> HookResult:
        return HookResult(success=True)

    manager.add_hook(speak_the_reply, events=[HookEvent.STOP])

    await manager.execute_hooks(HookEvent.STOP, {})

    assert seen == [("speak_the_reply", True), ("speak_the_reply", False)]


@pytest.mark.asyncio
async def test_the_observer_is_told_the_hook_finished_even_when_it_raises():
    """A hook that throws must not leave its name on the line for good."""
    manager = HookManager(search_dirs=[])
    seen: list[tuple[str, bool]] = []
    manager.hook_state_observer = lambda name, running: seen.append((name, running))

    async def exploding(context: HookContext) -> HookResult:
        raise RuntimeError("judge crashed")

    manager.add_hook(exploding, events=[HookEvent.STOP])

    results = await manager.execute_hooks(HookEvent.STOP, {})

    assert seen == [("exploding", True), ("exploding", False)]
    assert [result.success for result in results] == [False]
