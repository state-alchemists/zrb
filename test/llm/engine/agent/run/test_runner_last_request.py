"""A turn hands its last answered request to the Stop hooks, for a fork to continue.

These run whole turns against an in-memory model (`TestModel`) through zrb's own
`create_agent` and `run_agent`, so the recorder sees what a turn really sends:
history processors applied, the run's paced wrapper around the model.
"""

import pytest
from pydantic_ai.messages import TextPart, ToolReturnPart
from pydantic_ai.models.test import TestModel

from zrb.llm.capabilities.hook.builtin import BUILTIN_HOOK_FACTORIES
from zrb.llm.capabilities.hook.contracts.interface import HookContext, HookResult
from zrb.llm.capabilities.hook.contracts.types import HookEvent
from zrb.llm.capabilities.hook.manager import HookManager
from zrb.llm.contracts.config.limiter import LLMLimiter
from zrb.llm.engine.agent.common import create_agent
from zrb.llm.engine.agent.run.runner import run_agent


def echo() -> str:
    """Answer with a word, so the turn has a tool round."""
    return "pong"


async def _stop_payload(monkeypatch, model: TestModel) -> dict:
    monkeypatch.setattr(
        "zrb.llm.capabilities.hook.manager.manager.BUILTIN_HOOK_FACTORIES",
        tuple(
            factory
            for factory in BUILTIN_HOOK_FACTORIES
            if factory.name != "finish-nudge"
        ),
    )
    captured: list = []

    async def record(context: HookContext) -> HookResult:
        captured.append(context.event_data)
        return HookResult(success=True)

    manager = HookManager(search_dirs=[])
    manager.add_hook(record, events=[HookEvent.STOP])
    limiter = LLMLimiter()
    limiter.pacing_enabled = True
    await run_agent(
        agent=create_agent(model=model, tools=[echo], yolo=True, resolve_model=False),
        message="ping",
        message_history=[],
        limiter=limiter,
        hook_manager=manager,
    )
    assert len(captured) == 1
    return captured[0]


@pytest.mark.asyncio
async def test_stop_carries_the_turns_last_request_and_its_answer(monkeypatch):
    model = TestModel(call_tools=["echo"], custom_output_text="done")
    payload = await _stop_payload(monkeypatch, model)

    snapshot = payload["last_request"]
    # The model under the run's paced wrapper: the wrapper ends with the run.
    assert snapshot.model is model
    # The last request is the round after the tool: it carries the tool's return.
    assert any(
        isinstance(part, ToolReturnPart) and part.content == "pong"
        for part in snapshot.messages[-1].parts
    )
    assert [
        part.content for part in snapshot.response.parts if isinstance(part, TextPart)
    ] == ["done"]
    assert snapshot.conversation[-1] is snapshot.response
    assert [tool.name for tool in snapshot.parameters.function_tools] == ["echo"]


@pytest.mark.asyncio
async def test_a_turn_without_tools_records_its_only_request(monkeypatch):
    model = TestModel(call_tools=[], custom_output_text="hello")
    payload = await _stop_payload(monkeypatch, model)

    snapshot = payload["last_request"]
    assert len(snapshot.messages) == 1
    assert snapshot.response.parts[0].content == "hello"
