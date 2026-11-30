"""The per-minute budget is spent per model request, not per turn.

`LLM_MAX_REQUEST_PER_MINUTE` is documented as "Max API requests per minute". A
turn with tool calls makes one request per round inside a single `agent.run()`,
so pacing the turn once — before its first request, from the pre-tool history —
left every round after it unrecorded and undershot the budget by that number of
rounds. These run a whole turn against an in-memory model (`TestModel`, no
provider) and count what the limiter was asked for.
"""

import pytest
from pydantic_ai.messages import ModelMessage, ModelRequest, UserPromptPart
from pydantic_ai.models.test import TestModel

from zrb.llm.contracts.config.limiter import LLMLimiter
from zrb.llm.engine.agent.common import create_agent
from zrb.llm.engine.agent.run.runner import run_agent


class RecordingLimiter(LLMLimiter):
    """A real limiter that keeps the size each request was paced at.

    Subclassed rather than mocked so the pacing it records is the pacing a run
    gets: `acquire` still decides what fits the budget, and nothing here waits.
    """

    def __init__(self):
        super().__init__()
        self.pacing_enabled = True
        self.paced: list[int | None] = []

    async def acquire(self, content, notifier=None, estimated_tokens=None):
        self.paced.append(estimated_tokens)
        await super().acquire(
            content, notifier=notifier, estimated_tokens=estimated_tokens
        )


def echo() -> str:
    """Answer with a word, so the model has a tool to call before it continues."""
    return "pong"


def _agent(call_tools: list[str] | None = None):
    """An in-memory model agent: no tool call unless a test names one."""
    return create_agent(
        model=TestModel(call_tools=call_tools or []),
        tools=[echo],
        yolo=True,
        resolve_model=False,
    )


@pytest.mark.asyncio
async def test_a_tool_round_spends_a_request_for_every_model_call():
    """One turn, two requests: the round that calls the tool, and the one after it."""
    limiter = RecordingLimiter()

    await run_agent(
        agent=_agent(["echo"]), message="ping", message_history=[], limiter=limiter
    )

    assert len(limiter.paced) == 2


@pytest.mark.asyncio
async def test_the_turn_measures_its_first_request_and_the_rounds_count_themselves():
    """Only the request the fit measured arrives sized; the later rounds count.

    Re-measuring the first one would walk a history the fit has just counted,
    and crediting a later round with that number would spend the turn's size
    again for a request that tool returns have since grown.
    """
    limiter = RecordingLimiter()

    await run_agent(
        agent=_agent(["echo"]), message="ping", message_history=[], limiter=limiter
    )

    # No history, and a prompt of four characters: the count `_prepare_history`
    # made while fitting, handed over rather than repeated at the boundary.
    assert limiter.paced[0] == limiter.count_tokens("ping")
    assert limiter.paced[1] is None


@pytest.mark.asyncio
async def test_a_request_with_no_prompt_text_is_paced_too():
    """A turn can arrive with no words of its own and still asks the model.

    It used to return before `acquire` when the prompt was empty, so the
    request it made was neither counted nor paced.
    """
    limiter = RecordingLimiter()
    history: list[ModelMessage] = [
        ModelRequest(parts=[UserPromptPart(content="earlier")])
    ]

    await run_agent(
        agent=_agent(), message=None, message_history=history, limiter=limiter
    )

    assert len(limiter.paced) == 1
