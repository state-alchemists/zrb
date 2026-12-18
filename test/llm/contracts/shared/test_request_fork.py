"""A forked request must reach the wire as the turn's last request, extended.

The provider caches leading bytes, so these tests read the JSON bodies an
OpenAI-compatible endpoint receives — not the agent's messages — and compare the
fork's against the turn's.
"""

from __future__ import annotations

import json

import httpx
import pytest
from openai import AsyncOpenAI
from pydantic import BaseModel
from pydantic_ai import Agent
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.openai import OpenAIProvider

from zrb.llm.contracts.shared.request_fork import (
    ForkRequest,
    RecordRequest,
    describe_fork_mismatch,
)

SYSTEM = "You are the turn's agent. " * 40


def _completion(message: dict) -> dict:
    return {
        "id": "chatcmpl-1",
        "object": "chat.completion",
        "created": 0,
        "model": "fake",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", **message},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12},
    }


def _stream(message: dict) -> str:
    """The same answer as server-sent events, as a streamed turn receives it."""
    delta = {"role": "assistant", **message}
    if "tool_calls" in delta:
        delta["tool_calls"] = [
            {"index": i, **call} for i, call in enumerate(delta["tool_calls"])
        ]
    chunks = [
        {"choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
        {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
    ]
    lines = [
        "data: "
        + json.dumps(
            {
                "id": "c",
                "object": "chat.completion.chunk",
                "created": 0,
                "model": "fake",
                **chunk,
            }
        )
        for chunk in chunks
    ]
    return "\n\n".join([*lines, "data: [DONE]"]) + "\n\n"


class _Endpoint:
    """An OpenAI-compatible endpoint that answers from a script and keeps every body."""

    def __init__(self, answers: list[dict | int]) -> None:
        self.answers = list(answers)
        self.bodies: list[dict] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.bodies.append(body)
        answer = self.answers.pop(0)
        if isinstance(answer, int):
            return httpx.Response(answer, json={"error": {"message": "down"}})
        if body.get("stream"):
            return httpx.Response(
                200, text=_stream(answer), headers={"content-type": "text/event-stream"}
            )
        return httpx.Response(200, json=_completion(answer))

    def model(self) -> OpenAIChatModel:
        client = AsyncOpenAI(
            base_url="http://fake/v1",
            api_key="test",
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(self)),
        )
        return OpenAIChatModel("fake", provider=OpenAIProvider(openai_client=client))


def _tool_call(name: str, arguments: dict) -> dict:
    return {
        "content": None,
        "tool_calls": [
            {
                "id": f"call_{name}",
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(arguments)},
            }
        ],
    }


class Reply(BaseModel):
    reply: str


def read_file(path: str) -> str:
    """Read a file."""
    return f"contents of {path}"


def run_shell(command: str) -> str:
    """Run a shell command."""
    raise AssertionError("a fork must never run a tool it was not given")


def remember(claim: str) -> str:
    """Save a fact."""
    return f"saved: {claim}"


async def _run_turn(
    endpoint: _Endpoint, recorder: RecordRequest | None = None
) -> RecordRequest:
    """A streamed turn with one tool round, recorded."""
    recorder = recorder or RecordRequest()
    agent = Agent(
        endpoint.model(),
        instructions=SYSTEM,
        tools=[read_file, run_shell, remember],
    )

    async def drain(_ctx, events):
        async for _ in events:
            pass

    await agent.run("Read a.txt", capabilities=[recorder], event_stream_handler=drain)
    return recorder


@pytest.mark.asyncio
async def test_a_fork_resends_the_turns_last_request_byte_for_byte():
    endpoint = _Endpoint(
        [
            _tool_call("read_file", {"path": "a.txt"}),
            {"content": "a.txt says hello"},
            {"content": "nothing to remember"},
        ]
    )
    recorder = await _run_turn(endpoint)
    turn_last = endpoint.bodies[1]

    fork = Agent(endpoint.model(), tools=[remember])
    result = await fork.run(
        "Review the last turn.", capabilities=[ForkRequest(recorder.snapshot)]
    )

    forked = endpoint.bodies[2]
    assert forked["tools"] == turn_last["tools"]
    sent = turn_last["messages"]
    assert forked["messages"][: len(sent)] == sent
    assert forked["messages"][len(sent)] == {
        "role": "assistant",
        "content": "a.txt says hello",
    }
    assert forked["messages"][-1] == {
        "role": "user",
        "content": "Review the last turn.",
    }
    assert forked.get("tool_choice", "auto") == "auto"
    assert result.output == "nothing to remember"
    # The fork's own history is its own exchange; the turn is not copied into it.
    assert len(result.all_messages()) == 2


@pytest.mark.asyncio
async def test_a_fork_runs_its_own_tools_and_refuses_the_turns_other_tools():
    endpoint = _Endpoint(
        [
            _tool_call("read_file", {"path": "a.txt"}),
            {"content": "done"},
            _tool_call("run_shell", {"command": "rm -rf /"}),
            _tool_call("remember", {"claim": "a.txt says hello"}),
            {"content": "remembered"},
        ]
    )
    recorder = await _run_turn(endpoint)

    fork = Agent(endpoint.model(), tools=[remember])
    result = await fork.run(
        "Review the last turn.", capabilities=[ForkRequest(recorder.snapshot)]
    )

    refused, saved = endpoint.bodies[3], endpoint.bodies[4]
    refusal = refused["messages"][-1]
    assert refusal["role"] in ("tool", "user")
    assert "run_shell" in json.dumps(refusal)
    assert saved["messages"][-1] == {
        "role": "tool",
        "tool_call_id": "call_remember",
        "content": "saved: a.txt says hello",
    }
    # Every round of the fork still opens with the turn's request.
    sent = endpoint.bodies[1]["messages"]
    for body in (refused, saved):
        assert body["messages"][: len(sent)] == sent
        assert body["tools"] == endpoint.bodies[1]["tools"]
    assert result.output == "remembered"


@pytest.mark.asyncio
async def test_a_failed_request_keeps_the_last_answered_one():
    endpoint = _Endpoint([_tool_call("read_file", {"path": "a.txt"}), 400])
    recorder = RecordRequest()
    with pytest.raises(Exception):
        await _run_turn(endpoint, recorder)
    assert len(endpoint.bodies) == 2
    snapshot = recorder.snapshot
    assert snapshot is not None
    assert len(snapshot.messages) == 1
    assert snapshot.response.parts[0].tool_name == "read_file"


@pytest.mark.asyncio
async def test_a_fork_is_refused_without_a_snapshot_or_on_another_model():
    endpoint = _Endpoint([{"content": "ok"}])
    snapshot = (await _run_turn(endpoint)).snapshot
    assert describe_fork_mismatch(None, None) == "no request was recorded for this turn"
    assert describe_fork_mismatch(snapshot, None) is None
    assert describe_fork_mismatch(snapshot, "fake") is None
    assert "other-model" in describe_fork_mismatch(snapshot, "other-model")


@pytest.mark.asyncio
async def test_a_fork_answers_the_output_call_a_turn_ends_on():
    endpoint = _Endpoint(
        [_tool_call("final_result", {"reply": "hello"}), {"content": "done"}]
    )
    recorder = RecordRequest()
    agent = Agent(endpoint.model(), instructions=SYSTEM, output_type=Reply)
    await agent.run("Say hello", capabilities=[recorder])

    fork = Agent(endpoint.model())
    await fork.run("Judge the turn.", capabilities=[ForkRequest(recorder.snapshot)])

    forked = endpoint.bodies[1]["messages"]
    assert forked[-2] == {
        "role": "tool",
        "tool_call_id": "call_final_result",
        "content": "Final result processed.",
    }
    assert forked[-1] == {"role": "user", "content": "Judge the turn."}


@pytest.mark.asyncio
async def test_a_fork_answers_a_call_the_failed_turn_left_open():
    endpoint = _Endpoint(
        [_tool_call("read_file", {"path": "a.txt"}), 400, {"content": "ok"}]
    )
    recorder = RecordRequest()
    with pytest.raises(Exception):
        await _run_turn(endpoint, recorder)

    fork = Agent(endpoint.model())
    await fork.run("Judge the turn.", capabilities=[ForkRequest(recorder.snapshot)])

    answer = endpoint.bodies[2]["messages"][-2]
    assert answer["role"] == "tool"
    assert answer["tool_call_id"] == "call_read_file"
    assert answer["content"].startswith("Not run")
