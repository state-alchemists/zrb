"""A hook given the turn's last request continues it on the wire.

The turn is built by zrb's own `create_agent`, as the chat builds it, so what
zrb adds to a request (the search-tool declaration, its settings) is part of the
prefix the hook must resend unchanged.
"""

import pytest

from zrb.llm.capabilities.hook.execution.creator import run_llm_hook
from zrb.llm.contracts.shared.request_snapshot import RecordRequest
from zrb.llm.engine.agent.common import create_agent


def Read(path: str) -> str:
    """Read a file."""
    return f"contents of {path}"


def Shell(command: str) -> str:
    """Run a shell command."""
    raise AssertionError("a forked hook must never run a tool it was not given")


async def _record_turn(endpoint) -> RecordRequest:
    recorder = RecordRequest()
    agent = create_agent(
        model=endpoint.model(),
        system_prompt="You are the turn's agent.",
        tools=[Read, Shell],
        yolo=True,
        resolve_model=False,
    )
    await agent.run("Fix a.txt", capabilities=[recorder])
    return recorder


@pytest.mark.asyncio
async def test_a_forked_hook_resends_the_turn_and_asks_its_task_last(
    openai_endpoint, tool_call_answer
):
    endpoint = openai_endpoint(
        [
            {"content": "a.txt is fixed."},
            tool_call_answer("Shell", {"command": "rm -rf /"}),
            {"content": "unfinished — the tests were never run."},
        ]
    )
    snapshot = (await _record_turn(endpoint)).snapshot
    turn = endpoint.bodies[0]

    result = await run_llm_hook(
        kind="agent",
        model=endpoint.model(),
        system_prompt="Judge the turn.",
        user_prompt="The turn began with: Fix a.txt",
        tools=[Read],
        auto_approve=True,
        fork=snapshot,
    )

    assert result.success is True
    assert result.output == "unfinished — the tests were never run."
    first, refused = endpoint.bodies[1], endpoint.bodies[2]
    for body in (first, refused):
        assert body["tools"] == turn["tools"]
        assert body["messages"][: len(turn["messages"])] == turn["messages"]
    # The task is the last thing read, under the turn's own system prompt.
    assert first["messages"][-1] == {
        "role": "user",
        "content": "The turn began with: Fix a.txt\n\nJudge the turn.",
    }
    assert [m["role"] for m in first["messages"]].count("system") == 1
    # The refusal names the tool, then re-aligns the hook to its tools and task.
    refusal = str(refused["messages"][-1])
    assert "Shell" in refusal
    assert "You may call only Read." in refusal
    assert "Your one task is the one the last user message gives" in refusal


@pytest.mark.asyncio
async def test_a_hook_on_another_model_refuses_the_fork(openai_endpoint):
    endpoint = openai_endpoint([{"content": "done"}])
    snapshot = (await _record_turn(endpoint)).snapshot

    result = await run_llm_hook(
        kind="agent",
        model="openai:another-model",
        system_prompt="Judge the turn.",
        user_prompt="",
        fork=snapshot,
    )

    assert result.success is False
    assert "another-model" in (result.output or "")
    assert len(endpoint.bodies) == 1


@pytest.mark.asyncio
async def test_a_judge_that_answers_through_the_turns_reply_tool_is_still_read(
    openai_endpoint, tool_call_answer
):
    """A voice turn ends on `final_result`, so the judge repeats the call. It holds
    only its read tools: the verdict in the call is kept, not refused until the
    run fails and the turn goes unjudged."""
    from zrb.llm.contracts.util.spoken_reply import SpokenReply

    endpoint = openai_endpoint(
        [
            tool_call_answer("final_result", {"spoken": "Fixed.", "body": "a.txt"}),
            tool_call_answer(
                "final_result",
                {"spoken": "", "body": "unfinished: the tests were never run."},
            ),
        ]
    )
    recorder = RecordRequest()
    agent = create_agent(
        model=endpoint.model(),
        system_prompt="You are the turn's agent.",
        tools=[Read],
        output_type=SpokenReply,
        yolo=True,
        resolve_model=False,
    )
    await agent.run("Fix a.txt", capabilities=[recorder])

    result = await run_llm_hook(
        kind="agent",
        model=endpoint.model(),
        system_prompt="Judge the turn.",
        user_prompt="The turn began with: Fix a.txt",
        tools=[Read],
        auto_approve=True,
        fork=recorder.snapshot,
    )

    assert result.success is True
    assert result.output == "unfinished: the tests were never run."
    assert len(endpoint.bodies) == 2
