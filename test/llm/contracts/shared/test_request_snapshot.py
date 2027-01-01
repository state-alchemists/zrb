"""A forked request must reach the wire as the turn's last request, extended.

The provider caches leading bytes, so these tests read the JSON bodies an
OpenAI-compatible endpoint receives — not the agent's messages — and compare the
fork's against the turn's.
"""

from __future__ import annotations

import copy
import json
import logging
from collections import deque
from dataclasses import replace

import pytest
from pydantic import BaseModel
from pydantic_ai import Agent
from pydantic_ai.messages import (
    ModelRequest,
    ModelResponse,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models import ModelRequestParameters
from pydantic_ai.models.test import TestModel

from zrb.llm.contracts.shared import request_snapshot_registry
from zrb.llm.contracts.shared.request_log import prompt_digest
from zrb.llm.contracts.shared.request_snapshot import (
    ForkRequest,
    RecordRequest,
    RequestSnapshot,
    describe_fork_mismatch,
    describe_history_divergence,
    find_extended_request,
    find_request_for,
    remember_request,
)

SYSTEM = "You are the turn's agent. " * 40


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


async def _run_turn(endpoint, recorder: RecordRequest | None = None) -> RecordRequest:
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
async def test_a_fork_resends_the_turns_last_request_byte_for_byte(
    openai_endpoint, tool_call_answer
):
    endpoint = openai_endpoint(
        [
            tool_call_answer("read_file", {"path": "a.txt"}),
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
async def test_a_fork_runs_its_own_tools_and_refuses_the_turns_other_tools(
    openai_endpoint, tool_call_answer
):
    endpoint = openai_endpoint(
        [
            tool_call_answer("read_file", {"path": "a.txt"}),
            {"content": "done"},
            tool_call_answer("run_shell", {"command": "rm -rf /"}),
            tool_call_answer("remember", {"claim": "a.txt says hello"}),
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
async def test_a_failed_request_keeps_the_last_answered_one(
    openai_endpoint, tool_call_answer
):
    endpoint = openai_endpoint([tool_call_answer("read_file", {"path": "a.txt"}), 400])
    recorder = RecordRequest()
    with pytest.raises(Exception):
        await _run_turn(endpoint, recorder)
    assert len(endpoint.bodies) == 2
    snapshot = recorder.snapshot
    assert snapshot is not None
    assert len(snapshot.messages) == 1
    assert snapshot.response.parts[0].tool_name == "read_file"


@pytest.mark.asyncio
async def test_a_fork_is_refused_without_a_snapshot_or_on_another_model(
    openai_endpoint,
):
    endpoint = openai_endpoint([{"content": "ok"}])
    snapshot = (await _run_turn(endpoint)).snapshot
    assert describe_fork_mismatch(None, None) == "no request was recorded for this turn"
    assert describe_fork_mismatch(snapshot, None) is None
    assert describe_fork_mismatch(snapshot, "fake") is None
    assert describe_fork_mismatch(snapshot, "openai:fake") is None
    assert describe_fork_mismatch(snapshot, endpoint.model()) is None
    assert "other-model" in describe_fork_mismatch(snapshot, "other-model")


@pytest.mark.asyncio
async def test_a_fork_answers_the_output_call_a_turn_ends_on(
    openai_endpoint, tool_call_answer
):
    endpoint = openai_endpoint(
        [tool_call_answer("final_result", {"reply": "hello"}), {"content": "done"}]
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


@pytest.mark.xfail(
    strict=True,
    reason="the snapshot shares its messages, so an in-place rewrite reaches the fork",
)
@pytest.mark.asyncio
async def test_a_rewrite_of_the_turns_history_after_it_was_recorded_stays_out_of_the_fork(
    openai_endpoint, tool_call_answer
):
    """The snapshot is what the provider cached, not a view on a moving history.

    History processors rewrite tool results as the conversation grows. A
    snapshot that shares those message objects would replay the rewritten text,
    and the provider would match none of the prefix it was given.
    """
    endpoint = openai_endpoint(
        [
            tool_call_answer("read_file", {"path": "a.txt"}),
            {"content": "a.txt says hello"},
            {"content": "nothing to remember"},
        ]
    )
    recorder = await _run_turn(endpoint)
    turn_last = endpoint.bodies[-1]

    # What a later pruning pass does to the history the turn left behind.
    for message in recorder.snapshot.messages:
        for index, part in enumerate(message.parts):
            if isinstance(part, ToolReturnPart) and isinstance(part.content, str):
                message.parts[index] = replace(
                    part, content="pruned: kept 12 of 900 tokens"
                )

    fork = Agent(endpoint.model(), tools=[remember])
    await fork.run(
        "Review the last turn.", capabilities=[ForkRequest(recorder.snapshot)]
    )

    sent = turn_last["messages"]
    assert endpoint.bodies[-1]["messages"][: len(sent)] == sent


@pytest.mark.asyncio
async def test_a_fork_on_a_reply_turn_keeps_the_turns_tools(
    openai_endpoint, tool_call_answer
):
    """A cache is read on the tool definitions as well as the messages.

    A turn that answers through an output tool ends on a call to it, and the
    fork allows a text answer. If that changes the tool list, the fork pays for
    a conversation the provider already holds.
    """
    endpoint = openai_endpoint(
        [tool_call_answer("final_result", {"reply": "hello"}), {"content": "done"}]
    )
    recorder = RecordRequest()
    agent = Agent(endpoint.model(), instructions=SYSTEM, output_type=Reply)
    await agent.run("Say hello", capabilities=[recorder])
    turn_last = endpoint.bodies[0]

    fork = Agent(endpoint.model())
    await fork.run("Judge the turn.", capabilities=[ForkRequest(recorder.snapshot)])
    forked = endpoint.bodies[1]

    def names(body: dict) -> list[str]:
        return [tool.get("function", {}).get("name") for tool in body.get("tools", [])]

    assert names(forked) == names(
        turn_last
    ), f"turn tools {names(turn_last)} against fork tools {names(forked)}"
    assert forked.get("tool_choice", "auto") == turn_last.get("tool_choice", "auto")


@pytest.mark.asyncio
async def test_a_fork_answers_a_call_the_failed_turn_left_open(
    openai_endpoint, tool_call_answer
):
    endpoint = openai_endpoint(
        [tool_call_answer("read_file", {"path": "a.txt"}), 400, {"content": "ok"}]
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


@pytest.mark.asyncio
async def test_a_call_the_history_answered_gets_that_answer_once(
    openai_endpoint, tool_call_answer
):
    """A turn that ran its tool and ended before sending the result: the fork
    sends what the tool returned, not a stand-in, and answers the call once."""
    endpoint = openai_endpoint(
        [tool_call_answer("read_file", {"path": "a.txt"}), 400, {"content": "ok"}]
    )
    recorder = RecordRequest()
    with pytest.raises(Exception):
        await _run_turn(endpoint, recorder)
    ran = ToolReturnPart(
        tool_name="read_file",
        content="contents of a.txt",
        tool_call_id="call_read_file",
    )
    snapshot = replace(recorder.snapshot, answers=(ran,))

    fork = Agent(endpoint.model())
    await fork.run("Judge the turn.", capabilities=[ForkRequest(snapshot)])

    tool_messages = [
        message
        for message in endpoint.bodies[2]["messages"]
        if message.get("tool_call_id") == "call_read_file" and message["role"] == "tool"
    ]
    assert [message["content"] for message in tool_messages] == ["contents of a.txt"]


@pytest.mark.asyncio
async def test_a_fork_of_a_moved_on_history_sends_the_prompt_that_moved_it(
    openai_endpoint, tool_call_answer
):
    """The wire request is the turn's, then the history's own prompt, then the
    fork's task: the cached prefix stays, the newest words are not lost."""
    endpoint = openai_endpoint(
        [
            tool_call_answer("read_file", {"path": "a.txt"}),
            {"content": "a.txt says hello"},
            {"content": "nothing to remember"},
        ]
    )
    recorder = await _run_turn(endpoint)
    turn_last = endpoint.bodies[1]
    remember_request(recorder.snapshot)
    opened = ModelRequest(parts=[UserPromptPart(content="Actually, the other file.")])
    point = find_extended_request([*recorder.snapshot.conversation, opened])
    assert point is not None

    fork = Agent(endpoint.model(), tools=[remember])
    await fork.run("Review the last turn.", capabilities=[ForkRequest(point)])

    sent = endpoint.bodies[2]["messages"]
    assert sent[: len(turn_last["messages"])] == turn_last["messages"]
    assert sent[-2] == {"role": "user", "content": "Actually, the other file."}
    assert sent[-1] == {"role": "user", "content": "Review the last turn."}


def test_a_history_that_diverged_names_where(monkeypatch):
    monkeypatch.setattr(request_snapshot_registry, "_remembered", deque(maxlen=8))
    assert "no request is recorded" in describe_history_divergence([])


def _fork_lines(caplog) -> list[str]:
    return [
        record.getMessage()
        for record in caplog.records
        if record.getMessage().startswith("Fork:")
    ]


@pytest.mark.asyncio
async def test_a_fork_says_its_request_is_the_turns_and_carries_its_digest(
    openai_endpoint, tool_call_answer, caplog
):
    """The line joins `request-YYYY-MM.jsonl`: equal digests, the same messages."""
    endpoint = openai_endpoint(
        [
            tool_call_answer("read_file", {"path": "a.txt"}),
            {"content": "a.txt says hello"},
            {"content": "nothing to remember"},
        ]
    )
    recorder = await _run_turn(endpoint)
    fork = Agent(endpoint.model(), tools=[remember])

    with caplog.at_level(logging.INFO):
        await fork.run(
            "Review the last turn.", capabilities=[ForkRequest(recorder.snapshot)]
        )

    line = _fork_lines(caplog)[-1]
    assert "the recorded request is unchanged" in line
    assert f"turn digest {prompt_digest(recorder.snapshot.messages)}" in line
    assert "function tools 3" in line


@pytest.mark.asyncio
async def test_the_forks_line_names_the_message_a_rewrite_changed(
    openai_endpoint, tool_call_answer, caplog
):
    """A prefix pays for a request the provider cannot match; say which message."""
    endpoint = openai_endpoint(
        [
            tool_call_answer("read_file", {"path": "a.txt"}),
            {"content": "a.txt says hello"},
            {"content": "nothing to remember"},
        ]
    )
    recorder = await _run_turn(endpoint)
    for message in recorder.snapshot.messages:
        for index, part in enumerate(message.parts):
            if isinstance(part, ToolReturnPart) and isinstance(part.content, str):
                message.parts[index] = replace(
                    part, content="pruned: kept 12 of 900 tokens"
                )
    fork = Agent(endpoint.model(), tools=[remember])

    with caplog.at_level(logging.INFO):
        await fork.run(
            "Review the last turn.", capabilities=[ForkRequest(recorder.snapshot)]
        )

    line = _fork_lines(caplog)[-1]
    assert "the recorded request changed at message" in line
    assert "tool-return:" in line
