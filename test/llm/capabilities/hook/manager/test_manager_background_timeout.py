"""A fire-and-forget hook is bounded: a hung one frees its concurrency slot."""

import asyncio

import pytest
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import FunctionModel

from zrb.llm.capabilities.hook.contracts.interface import HookContext, HookResult
from zrb.llm.capabilities.hook.contracts.schema import AgentHookConfig, HookConfig
from zrb.llm.capabilities.hook.contracts.types import HookEvent, HookType
from zrb.llm.capabilities.hook.execution.creator import run_llm_hook
from zrb.llm.capabilities.hook.execution.executor import get_hook_executor
from zrb.llm.capabilities.hook.execution.hook_deadline import (
    HookDeadline,
    get_hook_deadline,
)
from zrb.llm.capabilities.hook.manager import HookManager
from zrb.llm.capabilities.permission.capability import Capability, tag
from zrb.llm.engine.agent.common import wrap_tool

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


@pytest.mark.asyncio
async def test_a_background_hook_reads_the_budget_it_runs_under():
    """The manager's cancel is not a surprise: the hook can read how long it has."""
    seen: list[HookDeadline | None] = []

    async def read_budget(context: HookContext) -> HookResult:
        seen.append(get_hook_deadline())
        return HookResult(success=True)

    manager = HookManager(search_dirs=[])
    manager.add_hook(
        read_budget,
        events=[HookEvent.STOP],
        config=HookConfig(
            name="reads-budget",
            events=[HookEvent.STOP],
            type=HookType.AGENT,
            config=AgentHookConfig(system_prompt="x"),
            is_async=True,
            timeout=42.0,
        ),
    )

    await manager.execute_hooks(HookEvent.STOP, {})
    await manager.shutdown(drain=True)

    (deadline,) = seen
    assert deadline is not None and deadline.timeout == 42.0
    assert get_hook_deadline() is None


def _lookup(text: str) -> str:
    """Look something up."""
    return f"found {text}"


tag(_lookup, Capability.READ)


@pytest.mark.asyncio
async def test_a_slow_exploring_agent_hook_wraps_up_before_its_timeout(caplog):
    """A model that keeps looking things up finishes inside its budget, uncancelled.

    Each round takes 0.3 s of a 2 s budget and the model asks for a lookup as long
    as it is offered one. Without the budget it asks until the cancel; with it,
    the lookups are withdrawn at 60% of the budget and the next round answers.
    """
    rounds: list[list[str]] = []
    outcomes: list[HookResult] = []

    async def slow_model(messages, info) -> ModelResponse:
        await asyncio.sleep(0.3)
        offered = [tool.name for tool in info.function_tools]
        rounds.append(offered)
        if "_lookup" in offered:
            return ModelResponse(parts=[ToolCallPart("_lookup", {"text": "x"})])
        return ModelResponse(parts=[TextPart("skip")])

    async def review(context: HookContext) -> HookResult:
        outcomes.append(
            await run_llm_hook(
                kind="agent",
                model=FunctionModel(slow_model, stream_function=None),
                system_prompt="review",
                user_prompt="the turn",
                tools=[wrap_tool(_lookup)],
                auto_approve=True,
            )
        )
        return outcomes[-1]

    manager = HookManager(search_dirs=[])
    manager.add_hook(
        review,
        events=[HookEvent.STOP],
        config=HookConfig(
            name="slow-reviewer",
            events=[HookEvent.STOP],
            type=HookType.AGENT,
            config=AgentHookConfig(system_prompt="x"),
            is_async=True,
            timeout=2.0,
        ),
    )

    with caplog.at_level("WARNING"):
        await manager.execute_hooks(HookEvent.STOP, {})
        await manager.shutdown(drain=True)

    assert "timed out" not in caplog.text
    (outcome,) = outcomes
    assert outcome.success is True and outcome.output == "skip"
    assert rounds[0] == ["_lookup"] and rounds[-1] == []
