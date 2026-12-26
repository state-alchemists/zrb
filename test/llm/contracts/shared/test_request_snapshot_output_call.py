"""A fork that answers through the turn's output tool is read, not refused.

A reply-mode turn ends on its output tool, so the conversation a fork replays
shows that call as how an answer is given. The side agent holds no such tool;
`ForkRequest` reads a response made of those calls as the text they carry.
"""

from __future__ import annotations

from typing import Literal

import pytest
from pydantic import BaseModel
from pydantic_ai import Agent

from zrb.llm.contracts.shared.request_snapshot import ForkRequest, RecordRequest

SYSTEM = "You are the turn's agent. " * 40


def read_file(path: str) -> str:
    """Read a file."""
    return f"contents of {path}"


class SpokenLike(BaseModel):
    spoken: str
    body: str
    emotion: Literal["", "neutral", "happy"] = ""


async def _record_reply_turn(endpoint) -> RecordRequest:
    recorder = RecordRequest()
    agent = Agent(endpoint.model(), instructions=SYSTEM, output_type=SpokenLike)
    await agent.run("Say hello", capabilities=[recorder])
    return recorder


@pytest.mark.asyncio
async def test_a_fork_reads_a_call_to_the_turns_output_tool_as_its_text_answer(
    openai_endpoint, tool_call_answer
):
    """The conversation a fork replays ends on the output tool, so a model
    repeats it. The side agent holds no such tool: refusing the call three times
    fails the run, and the verdict it carried is lost."""
    endpoint = openai_endpoint(
        [
            tool_call_answer(
                "final_result", {"spoken": "hi", "body": "hello", "emotion": ""}
            ),
            tool_call_answer(
                "final_result",
                {
                    "spoken": "unfinished: the tests never ran",
                    "body": "Verdict: unfinished",
                    "emotion": "neutral",
                },
            ),
        ]
    )
    recorder = await _record_reply_turn(endpoint)

    fork = Agent(endpoint.model())
    result = await fork.run(
        "Judge the turn.", capabilities=[ForkRequest(recorder.snapshot)]
    )

    assert result.output == "unfinished: the tests never ran\n\nVerdict: unfinished"
    # Answered at once: no refusal was sent back.
    assert len(endpoint.bodies) == 2


@pytest.mark.asyncio
async def test_a_fork_leaves_an_output_call_with_no_text_to_the_refusal(
    openai_endpoint, tool_call_answer
):
    endpoint = openai_endpoint(
        [
            tool_call_answer("final_result", {"spoken": "hi", "body": "hello"}),
            tool_call_answer("final_result", {"spoken": "", "body": " "}),
            {"content": "unfinished"},
        ]
    )
    recorder = await _record_reply_turn(endpoint)

    fork = Agent(endpoint.model())
    result = await fork.run(
        "Judge the turn.", capabilities=[ForkRequest(recorder.snapshot, "Answer.")]
    )

    assert result.output == "unfinished"
    assert "Unknown tool name" in str(endpoint.bodies[2]["messages"][-1])


@pytest.mark.asyncio
async def test_a_fork_keeps_an_output_call_that_comes_with_a_tool_step(
    openai_endpoint, tool_call_answer
):
    endpoint = openai_endpoint(
        [
            tool_call_answer("final_result", {"spoken": "hi", "body": "hello"}),
            {
                "content": None,
                "tool_calls": [
                    {
                        "id": "call_read",
                        "type": "function",
                        "function": {
                            "name": "read_file",
                            "arguments": '{"path": "a.txt"}',
                        },
                    },
                    {
                        "id": "call_final",
                        "type": "function",
                        "function": {
                            "name": "final_result",
                            "arguments": '{"spoken": "x", "body": "not yet"}',
                        },
                    },
                ],
            },
            {"content": "done"},
        ]
    )
    recorder = await _record_reply_turn(endpoint)

    fork = Agent(endpoint.model(), tools=[read_file])
    result = await fork.run(
        "Judge the turn.", capabilities=[ForkRequest(recorder.snapshot)]
    )

    assert result.output == "done"
    assert "contents of a.txt" in str(endpoint.bodies[2]["messages"])


@pytest.mark.asyncio
async def test_a_fork_whose_agent_holds_the_output_tool_answers_through_it(
    openai_endpoint, tool_call_answer
):
    endpoint = openai_endpoint(
        [
            tool_call_answer("final_result", {"spoken": "hi", "body": "hello"}),
            tool_call_answer("final_result", {"spoken": "a", "body": "b"}),
        ]
    )
    recorder = await _record_reply_turn(endpoint)

    fork = Agent(endpoint.model(), output_type=SpokenLike)
    result = await fork.run(
        "Judge the turn.", capabilities=[ForkRequest(recorder.snapshot)]
    )

    assert result.output == SpokenLike(spoken="a", body="b")
