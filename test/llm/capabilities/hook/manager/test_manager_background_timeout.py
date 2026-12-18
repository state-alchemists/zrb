"""A fire-and-forget hook is bounded: a hung one frees its concurrency slot."""

import asyncio

import pytest

from zrb.llm.capabilities.hook.contracts.interface import HookContext, HookResult
from zrb.llm.capabilities.hook.contracts.schema import AgentHookConfig, HookConfig
from zrb.llm.capabilities.hook.contracts.types import HookEvent, HookType
from zrb.llm.capabilities.hook.execution.executor import get_hook_executor
from zrb.llm.capabilities.hook.manager import HookManager

_SLOTS = 4


def _add_hanging_hook(manager: HookManager, name: str, timeout: float) -> None:
    async def hang(context: HookContext) -> HookResult:
        await asyncio.sleep(3600)
        return HookResult(success=True)

    manager.add_hook(
        hang,
        events=[HookEvent.STOP],
        config=HookConfig(
            name=name,
            events=[HookEvent.STOP],
            type=HookType.AGENT,
            config=AgentHookConfig(system_prompt="x"),
            is_async=True,
            timeout=timeout,
        ),
    )


@pytest.mark.asyncio
async def test_hung_background_hooks_do_not_hold_every_slot_forever(caplog):
    """More hung hooks than slots still all finish once their timeout passes."""
    manager = HookManager(search_dirs=[])
    for index in range(_SLOTS + 2):
        _add_hanging_hook(manager, f"hung-{index}", timeout=0.1)

    await manager.execute_hooks(HookEvent.STOP, {})
    pending = list(manager.background_tasks)
    assert len(pending) == _SLOTS + 2

    with caplog.at_level("WARNING"):
        done, still = await asyncio.wait(pending, timeout=3.0)

    assert not still
    assert "timed out after 0.1s" in caplog.text
    await manager.shutdown(grace_seconds=1.0)


@pytest.mark.asyncio
async def test_background_hook_without_a_timeout_uses_the_executor_default(
    monkeypatch,
):
    """A hook that declares no timeout is still bounded, by the pool's default."""
    monkeypatch.setattr(get_hook_executor(), "default_timeout", 0.1)
    manager = HookManager(search_dirs=[])
    _add_hanging_hook(manager, "no-timeout", timeout=None)  # type: ignore[arg-type]

    await manager.execute_hooks(HookEvent.STOP, {})
    pending = list(manager.background_tasks)

    done, still = await asyncio.wait(pending, timeout=3.0)

    assert not still
    await manager.shutdown(grace_seconds=1.0)
