"""An agent hook writes its own registered name onto both usage writers.

`run_llm_hook` is the one site that files a hook's spend, and it is told which
hook it is running: the manager hands the registered name to the builder it
builds the callable with. Both writers get it, because the summed line and the
request rows under it join on `turn` — a name on one and not the other would
file one turn under two different hooks.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from zrb.llm.capabilities.hook.contracts.interface import HookContext
from zrb.llm.capabilities.hook.contracts.schema import AgentHookConfig
from zrb.llm.capabilities.hook.contracts.types import HookEvent
from zrb.llm.contracts.shared.usage_log import (
    COMPONENT_HOOK,
    current_caller,
    current_component,
)
from zrb.llm.engine.agent.hook_agent import create_agent_hook

_RECORDER = "zrb.llm.capabilities.hook.execution.creator"


@pytest.mark.asyncio
async def test_an_agent_hook_files_its_own_name_on_the_usage_line():
    config = AgentHookConfig(system_prompt="sp", model="fake-model")
    hook = create_agent_hook(config, "memory-recall")
    context = HookContext(event=HookEvent.NOTIFICATION, event_data={"a": 1})

    agent_cls = MagicMock()
    agent_cls.return_value.run = AsyncMock(return_value=MagicMock(output="ok"))

    with (
        patch(f"{_RECORDER}.resolve_configured_model", return_value="resolved"),
        patch(f"{_RECORDER}.create_agent", agent_cls),
        patch(f"{_RECORDER}.record_agent_usage") as line,
        patch(f"{_RECORDER}.record_standalone_requests") as rows,
    ):
        result = await hook(context)

    assert result.success is True
    assert line.call_args.kwargs["component"] == COMPONENT_HOOK
    assert line.call_args.kwargs["hook"] == "memory-recall"
    assert rows.call_args.kwargs["hook"] == "memory-recall"


@pytest.mark.asyncio
async def test_the_hooks_tool_rounds_run_under_its_own_name():
    """The rounds the runner writes inherit the hook instead of only its kind."""
    config = AgentHookConfig(system_prompt="sp", model="fake-model")
    hook = create_agent_hook(config, "memory-recall")
    context = HookContext(event=HookEvent.NOTIFICATION, event_data={"a": 1})
    seen: dict[str, str] = {}

    async def _run(_prompt: str) -> MagicMock:
        seen["component"] = current_component()
        seen["caller"] = current_caller()
        return MagicMock(output="ok")

    agent_cls = MagicMock()
    agent_cls.return_value.run = _run

    with (
        patch(f"{_RECORDER}.resolve_configured_model", return_value="resolved"),
        patch(f"{_RECORDER}.create_agent", agent_cls),
        patch(f"{_RECORDER}.record_agent_usage"),
        patch(f"{_RECORDER}.record_standalone_requests"),
    ):
        await hook(context)

    assert seen["component"] == COMPONENT_HOOK
    assert seen["caller"] == "memory-recall"
