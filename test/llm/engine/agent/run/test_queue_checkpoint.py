"""A message queued while a tool runs reaches the very next model request.

The stream handler used to hand queued messages over once the next response
began streaming, after that request was sent, so the model read a wait's
"the user sent a message" with no message behind it, and the words a round
later. These tests drive a real pydantic-ai run with a scripted model and look
at what each request carried.
"""

from typing import Any
from unittest.mock import MagicMock

import pytest
from pydantic_ai import Agent
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    UserPromptPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel

from zrb.llm.contracts.shared.input_source import KEYBOARD_INPUT
from zrb.llm.contracts.shared.live_delivery import steer_into_live_run
from zrb.llm.engine.agent.run.queue_checkpoint import (
    DeliverQueuedMessages,
    deliver_queued_messages,
    set_active_run_context,
)
from zrb.llm.presentation.ui.fallback.std_ui import StdUI


class _QueueingInput:
    """A UI input whose queue holds what a test put there, steered on demand."""

    def __init__(self, owner: "_QueueingUI") -> None:
        self._owner = owner

    def deliver_queued_messages_early(self) -> None:
        while self._owner.queued:
            text = self._owner.queued.pop(0)
            steer_into_live_run(
                self._owner.active_run_context, text, [], KEYBOARD_INPUT
            )


class _QueueingUI:
    def __init__(self) -> None:
        self.queued: list[str] = []
        self.active_run_context: Any = None
        self.input = _QueueingInput(self)


def _prompts(request: ModelMessage) -> list[str]:
    return [
        part.content
        for part in getattr(request, "parts", [])
        if isinstance(part, UserPromptPart) and isinstance(part.content, str)
    ]


@pytest.mark.asyncio
async def test_a_message_queued_during_a_tool_call_reaches_the_next_request():
    ui = _QueueingUI()
    seen: list[list[ModelMessage]] = []

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        seen.append(list(messages))
        if len(seen) == 1:
            return ModelResponse(parts=[ToolCallPart("wait", {}, tool_call_id="w")])
        return ModelResponse(parts=[TextPart("391")])

    agent = Agent(FunctionModel(respond))

    @agent.tool_plain
    def wait() -> str:
        ui.queued.append("what is 17 times 23?")
        return "[interrupted] The user sent a message."

    await agent.run("wait on it", capabilities=[DeliverQueuedMessages(ui)])

    second = seen[1]
    assert any(
        "what is 17 times 23?" in _prompts(message)
        for message in second
        if isinstance(message, ModelRequest)
    ), "the request after the tool result carries the message"


@pytest.mark.asyncio
async def test_a_message_queued_before_the_first_request_joins_it():
    """The run's context is registered before the first request, not only once
    events stream, so a message already waiting goes out with it."""
    ui = _QueueingUI()
    ui.queued.append("also check the docs")
    seen: list[list[ModelMessage]] = []

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        seen.append(list(messages))
        return ModelResponse(parts=[TextPart("ok")])

    await Agent(FunctionModel(respond)).run(
        "start", capabilities=[DeliverQueuedMessages(ui)]
    )

    assert any("also check the docs" in _prompts(m) for m in seen[0])
    assert ui.queued == []


@pytest.mark.asyncio
async def test_no_ui_hands_nothing_over_and_leaves_the_history_alone():
    seen: list[list[ModelMessage]] = []

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        seen.append(list(messages))
        return ModelResponse(parts=[TextPart("ok")])

    result = await Agent(FunctionModel(respond)).run(
        "start", capabilities=[DeliverQueuedMessages(None)]
    )

    assert result.output == "ok"
    assert [_prompts(m) for m in seen[0]] == [["start"]]


def test_a_ui_that_cannot_deliver_is_skipped():
    """A UI with no queue moves nothing, and no UI at all is skipped: the run
    goes on."""
    deliver_queued_messages(StdUI())
    deliver_queued_messages(None)


def test_delivery_asks_the_ui_to_take_what_is_ready():
    ui = MagicMock()
    ui.input = ui.tools = ui
    deliver_queued_messages(ui)

    ui.deliver_queued_messages_early.assert_called_once_with()


def test_clearing_the_run_clears_its_cut_signal_too():
    ui = MagicMock()
    set_active_run_context(ui, None)

    assert ui.active_run_context is None
    assert ui.shell_cut_signal is None
