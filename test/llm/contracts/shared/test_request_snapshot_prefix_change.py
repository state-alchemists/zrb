"""A recorded run compares every request it sends with the one before it.

Read through an OpenAI-compatible endpoint, so the comparison is of the request
the run put on the wire, not of the agent's own history.
"""

from __future__ import annotations

import pytest
from pydantic_ai import Agent

import zrb.llm.contracts.shared.request_snapshot as snapshot
from zrb.llm.contracts.shared.request_log.prefix_change import forget_requests
from zrb.llm.contracts.shared.request_snapshot import RecordRequest


def read_file(path: str) -> str:
    """Read a file."""
    return f"contents of {path}"


@pytest.fixture(autouse=True)
def _fresh_registry(monkeypatch):
    monkeypatch.setattr(snapshot, "current_conversation_name", lambda: "chat")
    forget_requests()
    yield
    forget_requests()


@pytest.mark.asyncio
async def test_a_tool_round_extends_the_request_before_it(
    openai_endpoint, tool_call_answer
):
    endpoint = openai_endpoint(
        [tool_call_answer("read_file", {"path": "a.txt"}), {"content": "done"}]
    )
    recorder = RecordRequest()
    agent = Agent(endpoint.model(), instructions="Be brief.", tools=[read_file])

    await agent.run("Read a.txt", capabilities=[recorder])

    assert recorder.prefix_changes == [None, {}]


@pytest.mark.asyncio
async def test_the_next_turn_under_new_instructions_reports_them(
    openai_endpoint, tool_call_answer
):
    endpoint = openai_endpoint([{"content": "one"}, {"content": "two"}])
    first = Agent(endpoint.model(), instructions="Be brief.", tools=[read_file])
    result = await first.run("Hi", capabilities=[RecordRequest()])

    recorder = RecordRequest()
    second = Agent(endpoint.model(), instructions="Be thorough.", tools=[read_file])
    await second.run(
        "Again", message_history=result.all_messages(), capabilities=[recorder]
    )

    assert recorder.prefix_changes == [{"instructions": True}]


@pytest.mark.asyncio
async def test_a_rename_keeps_the_conversation_it_compares_against(
    openai_endpoint, monkeypatch
):
    endpoint = openai_endpoint([{"content": "one"}, {"content": "two"}])
    agent = Agent(endpoint.model(), instructions="Be brief.", tools=[read_file])
    monkeypatch.setattr(snapshot, "current_conversation_name", lambda: "bold-arch-1234")
    result = await agent.run("Hi", capabilities=[RecordRequest()])

    monkeypatch.setattr(
        snapshot, "current_conversation_name", lambda: "bold-arch-1234-greetings"
    )
    recorder = RecordRequest()
    await agent.run(
        "Again", message_history=result.all_messages(), capabilities=[recorder]
    )

    assert recorder.prefix_changes == [{}]


@pytest.mark.asyncio
async def test_a_headless_run_is_compared_with_nothing(openai_endpoint, monkeypatch):
    monkeypatch.setattr(snapshot, "current_conversation_name", lambda: "")
    endpoint = openai_endpoint([{"content": "one"}, {"content": "two"}])
    agent = Agent(endpoint.model(), instructions="Be brief.")

    first, second = RecordRequest(), RecordRequest()
    await agent.run("Summarize a.txt", capabilities=[first])
    await agent.run("Summarize a.txt", capabilities=[second])

    assert first.prefix_changes == second.prefix_changes == [None]
