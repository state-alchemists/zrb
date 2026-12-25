"""One gate and one failure hook per tool call (``wrap_tool`` + ``wrap_toolset``)."""

from unittest.mock import AsyncMock, patch

import pytest


def _call_then_answer_model(tool_name: str):
    """A FunctionModel that calls *tool_name* once, then answers; records requests."""
    from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
    from pydantic_ai.models.function import FunctionModel

    requests: list = []

    def respond(messages, info):
        requests.append(messages)
        if len(requests) == 1:
            return ModelResponse(parts=[ToolCallPart(tool_name, {})])
        return ModelResponse(parts=[TextPart("done")])

    return FunctionModel(respond), requests


def _tool_result_text(messages) -> str:
    return " ".join(
        str(part.content)
        for message in messages
        for part in message.parts
        if part.part_kind == "tool-return"
    )


async def _run_agent_with_tool(tool, yolo=True):
    """Run a real agent that calls *tool* once; return (hook events, gate spy, texts)."""
    from zrb.llm.capabilities.hook.contracts.types import HookEvent
    from zrb.llm.engine.agent import tool_wrapper
    from zrb.llm.engine.agent.common import create_agent

    events: list[HookEvent] = []

    async def _execute(event, data, *args, **kwargs):
        events.append(event)
        return []

    model, requests = _call_then_answer_model(tool.__name__)
    agent = create_agent(model=model, tools=[tool], yolo=yolo, resolve_model=False)
    gate_calls = {"permission": 0, "sandbox": 0}
    real_permission, real_sandbox = (
        tool_wrapper.permission_gate,
        tool_wrapper.sandbox_gate,
    )

    def permission_spy(*args, **kwargs):
        gate_calls["permission"] += 1
        return real_permission(*args, **kwargs)

    def sandbox_spy(*args, **kwargs):
        gate_calls["sandbox"] += 1
        return real_sandbox(*args, **kwargs)

    with (
        patch(
            "zrb.llm.capabilities.hook.manager.manager.hook_manager.execute_hooks",
            AsyncMock(side_effect=_execute),
        ),
        patch.object(tool_wrapper, "permission_gate", permission_spy),
        patch.object(tool_wrapper, "sandbox_gate", sandbox_spy),
    ):
        await agent.run("go")
    return events, gate_calls, _tool_result_text(requests[-1])


@pytest.mark.asyncio
async def test_failing_builtin_tool_fires_post_tool_use_failure_once():
    """A raising tool fires PostToolUseFailure once and never PostToolUse."""
    from zrb.llm.capabilities.hook.contracts.types import HookEvent

    def explode():
        raise ValueError("boom")

    events, _, text = await _run_agent_with_tool(explode)

    assert events.count(HookEvent.POST_TOOL_USE_FAILURE) == 1
    assert HookEvent.POST_TOOL_USE not in events
    assert text == "Error executing tool explode: boom"


@pytest.mark.asyncio
async def test_succeeding_builtin_tool_fires_post_tool_use_not_failure():
    from zrb.llm.capabilities.hook.contracts.types import HookEvent

    def fine():
        return "ok"

    events, _, text = await _run_agent_with_tool(fine)

    assert events.count(HookEvent.POST_TOOL_USE) == 1
    assert HookEvent.POST_TOOL_USE_FAILURE not in events
    assert "ok" in text


@pytest.mark.asyncio
async def test_builtin_tool_gates_run_once_per_call():
    def fine():
        return "ok"

    _, gate_calls, _ = await _run_agent_with_tool(fine)

    assert gate_calls == {"permission": 1, "sandbox": 1}


@pytest.mark.asyncio
async def test_unguarded_wrap_tool_leaves_gates_and_errors_to_the_toolset():
    """`guarded=False` neither gates nor catches; the default still does both."""
    from zrb.llm.engine.agent.common import wrap_tool

    def explode():
        raise ValueError("boom")

    with pytest.raises(ValueError, match="boom"):
        await wrap_tool(explode, guarded=False).function()

    guarded = await wrap_tool(explode).function()
    assert guarded.metadata["error"] is True
    assert "boom" in str(guarded.return_value)
