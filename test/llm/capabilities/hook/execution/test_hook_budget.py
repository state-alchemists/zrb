"""An agent hook wraps up before its budget ends: lookups go, then every tool.

Driven through a real `Agent` on a `FunctionModel`, so what is asserted is what
the model is handed on each request: its tool list and its last message.
"""

import time

import pytest
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart, UserPromptPart
from pydantic_ai.models.function import FunctionModel

from zrb.llm.capabilities.hook.execution.hook_budget import (
    STOP_NOTICE,
    STOP_ROUND,
    WRAP_UP_NOTICE,
    WRAP_UP_ROUND,
    HookBudget,
)
from zrb.llm.capabilities.hook.execution.hook_deadline import (
    HookDeadline,
    get_hook_deadline,
    hook_deadline,
    hook_deadline_share,
)
from zrb.llm.capabilities.hook.execution.llm_runner import prepare_budget_capability
from zrb.llm.capabilities.permission.capability import Capability, tag
from zrb.llm.engine.agent.common import create_agent, wrap_tool

_TIMEOUT = 100.0


def lookup(text: str) -> str:
    """Look something up."""
    return f"found {text}"


def record(text: str) -> str:
    """Write a note."""
    return f"recorded {text}"


tag(lookup, Capability.READ)
tag(record, Capability.EDIT)


class _Model:
    """A model that calls *tool* while it is offered, and answers once it is not."""

    def __init__(self, tool: str) -> None:
        self.tool = tool
        self.offered: list[list[str]] = []
        self.last_message: list[str] = []

    def __call__(self, messages, info) -> ModelResponse:
        names = [tool.name for tool in info.function_tools]
        self.offered.append(names)
        self.last_message.append(
            "".join(
                str(part.content)
                for part in messages[-1].parts
                if isinstance(part, UserPromptPart)
            )
        )
        if self.tool in names:
            return ModelResponse(parts=[ToolCallPart(self.tool, {"text": "x"})])
        return ModelResponse(parts=[TextPart("done")])

    def agent(self, deadline: HookDeadline):
        return create_agent(
            model=FunctionModel(self),
            system_prompt="review",
            tools=[wrap_tool(lookup), wrap_tool(record)],
            resolve_model=False,
            yolo=True,
            capabilities=[HookBudget(deadline)],
        )


def _spent(fraction: float) -> HookDeadline:
    """A budget that is *fraction* used by the time the first request is made."""
    return HookDeadline(
        started_at=time.monotonic() - fraction * _TIMEOUT, timeout=_TIMEOUT
    )


@pytest.mark.asyncio
async def test_a_run_with_budget_to_spare_is_offered_everything():
    model = _Model("record")
    result = await model.agent(_spent(0.0)).run("go")

    # One request per round: a call, then the answer once the model has seen the
    # tool run (the model here answers only when its tool is gone, so it loops
    # until the round cap).
    assert model.offered[0] == ["lookup", "record"]
    assert all(WRAP_UP_NOTICE not in text for text in model.last_message[:7])
    assert result.output == "done"


@pytest.mark.asyncio
async def test_past_the_wrap_up_share_lookups_are_withheld_and_writes_kept():
    model = _Model("lookup")
    result = await model.agent(_spent(0.65)).run("go")

    assert model.offered[0] == ["record"]
    assert WRAP_UP_NOTICE in model.last_message[0]
    # The model asked for nothing it was not offered: it simply answered.
    assert result.output == "done"
    assert len(model.offered) == 1


@pytest.mark.asyncio
async def test_past_the_stop_share_no_tool_is_offered_and_the_run_answers():
    model = _Model("record")
    result = await model.agent(_spent(0.85)).run("go")

    assert model.offered == [[]]
    assert STOP_NOTICE in model.last_message[0]
    assert result.output == "done"


@pytest.mark.asyncio
async def test_the_notice_is_for_that_request_only():
    model = _Model("record")
    result = await model.agent(_spent(0.85)).run("go")

    history = "".join(
        str(part.content)
        for message in result.all_messages()
        for part in message.parts
        if isinstance(part, UserPromptPart)
    )
    assert "[SYSTEM NOTICE]" not in history


@pytest.mark.asyncio
async def test_a_lookup_loop_loses_its_lookups_at_the_wrap_up_round():
    """The clock is fresh; the round count alone ends a run that only searches."""
    model = _Model("lookup")
    result = await model.agent(_spent(0.0)).run("go")

    assert len(model.offered) == WRAP_UP_ROUND
    assert model.offered[WRAP_UP_ROUND - 2] == ["lookup", "record"]
    assert model.offered[-1] == ["record"]
    assert result.output == "done"


@pytest.mark.asyncio
async def test_a_write_loop_is_stopped_at_the_stop_round():
    model = _Model("record")
    result = await model.agent(_spent(0.0)).run("go")

    assert len(model.offered) == STOP_ROUND
    assert model.offered[WRAP_UP_ROUND - 1] == ["record"]
    assert model.offered[-1] == []
    assert STOP_NOTICE in model.last_message[-1]
    assert result.output == "done"


def test_a_hook_the_manager_does_not_bound_has_no_budget():
    assert prepare_budget_capability() == []


def test_a_bound_hook_gets_a_budget():
    with hook_deadline(10.0):
        (budget,) = prepare_budget_capability()
    assert isinstance(budget, HookBudget)


def test_a_share_is_a_part_of_what_is_left():
    with hook_deadline(100.0), hook_deadline_share(2):
        share = get_hook_deadline()

    assert share is not None
    assert 49.0 < share.timeout <= 50.0


def test_a_share_with_no_budget_bound_binds_nothing():
    with hook_deadline_share(3):
        assert get_hook_deadline() is None


def test_a_share_of_a_spent_budget_reads_as_over():
    with hook_deadline(0.001):
        time.sleep(0.01)
        with hook_deadline_share(2):
            share = get_hook_deadline()

    assert share is not None
    assert share.fraction_spent() >= 1.0
