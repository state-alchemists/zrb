"""The usage log counts tool calls and failures per tool name, names only."""

import json
from datetime import datetime, timezone
from unittest.mock import MagicMock

import pytest
from pydantic_ai import AgentRunResultEvent, DeferredToolRequests
from pydantic_ai.messages import (
    ModelRequest,
    ModelResponse,
    RetryPromptPart,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.usage import RunUsage

from zrb.config.config import CFG
from zrb.llm.contracts.config.limiter import LLMLimiter
from zrb.llm.contracts.shared.usage_log import (
    COMPONENT_HOOK,
    count_tool_calls,
    pending_tool_call_ids,
    read_records,
    record_agent_usage,
    record_usage,
    usage_store_path,
)
from zrb.llm.engine.agent.run.runner import run_agent

JANUARY = datetime(2026, 1, 15, 9, 30, tzinfo=timezone.utc)


@pytest.fixture
def usage_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(CFG, "LLM_USAGE_DIR", str(tmp_path), raising=False)
    return tmp_path


def _round():
    """One model round: two Reads (one fails its arguments), one Shell."""
    return [
        ModelResponse(
            parts=[
                ToolCallPart("Read", {"path": "/secret/plan.txt"}, "1"),
                ToolCallPart("Read", {"path": "/other"}, "2"),
                ToolCallPart("Shell", {"command": "echo hunter2"}, "3"),
            ]
        ),
        ModelRequest(
            parts=[
                ToolReturnPart("Read", "file body", "1"),
                ToolReturnPart("Read", "bad arguments", "2", outcome="retried"),
                ToolReturnPart("Shell", "boom", "3", outcome="failed"),
            ]
        ),
    ]


def test_calls_and_failures_are_counted_per_tool_name():
    calls, errors = count_tool_calls(_round())

    assert calls == {"Read": 2, "Shell": 1}
    assert errors == {"Read": 1, "Shell": 1}


def test_a_call_that_got_no_result_is_a_failure():
    """A name that does not exist is answered with no tool return at all.

    `/usage` read that silence as success and published a turn that had called
    27 Reads it never made. A call with no result did not work, whatever the
    reason the result is missing.
    """
    refused = [ModelResponse(parts=[ToolCallPart("read_file", {"path": "x"}, "1")])]

    calls, errors = count_tool_calls(refused)

    assert calls == {"read_file": 1}
    assert errors == {"read_file": 1}


def test_a_legacy_retry_prompt_answers_its_call_once():
    """Older history answers a call with a retry prompt; that is one failure."""
    legacy = [
        ModelResponse(parts=[ToolCallPart("Read", {"path": "x"}, "1")]),
        ModelRequest(
            parts=[RetryPromptPart("bad arguments", tool_name="Read", tool_call_id="1")]
        ),
    ]

    calls, errors = count_tool_calls(legacy)

    assert calls == {"Read": 1}
    assert errors == {"Read": 1}


def test_a_call_left_waiting_is_not_a_failure():
    """An approval the user has yet to give is silence on purpose."""
    waiting = [ModelResponse(parts=[ToolCallPart("Shell", {"command": "ls"}, "7")])]

    calls, errors = count_tool_calls(waiting, pending_call_ids={"7"})

    assert calls == {"Shell": 1}
    assert errors == {}


def test_a_message_without_tool_parts_counts_nothing():
    assert count_tool_calls([ModelRequest(parts=[]), MagicMock(parts=None)]) == (
        {},
        {},
    )


def test_the_output_call_is_the_answer_not_a_tool_call():
    """The call that carries the reply is not work done with a tool."""
    round_with_answer = _round() + [
        ModelResponse(
            parts=[ToolCallPart("final_result", {"spoken": "hi"}, "9")],
        )
    ]

    calls, errors = count_tool_calls(round_with_answer, output_tool_name="final_result")

    assert calls == {"Read": 2, "Shell": 1}
    assert errors == {"Read": 1, "Shell": 1}


def test_the_counts_decide_tool_calls_when_a_run_reports_them(usage_dir):
    """One record holds one definition: the table beside the total sums to it."""
    record_usage(
        RunUsage(input_tokens=10, requests=1, tool_calls=0),
        model="m",
        when=JANUARY,
        tool_counts={"Shell": 2},
    )

    (record,) = read_records()

    assert record.tool_calls == 2
    assert record.tool_calls == sum(record.tool_counts.values())


def test_the_counts_round_trip_through_the_file(usage_dir):
    record_usage(
        RunUsage(input_tokens=10),
        model="m",
        when=JANUARY,
        tool_counts={"Read": 2},
        tool_errors={"Read": 1},
    )

    (record,) = read_records()

    assert record.tool_counts == {"Read": 2}
    assert record.tool_errors == {"Read": 1}


def test_a_line_written_before_the_fields_existed_still_reads(usage_dir):
    old = {
        "timestamp": JANUARY.isoformat(),
        "model": "old-model",
        "session": "s",
        "kind": "turn",
        "input_tokens": 5,
        "output_tokens": 1,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
        "reasoning_tokens": 0,
        "requests": 1,
        "tool_calls": 2,
        "unmeasured_requests": 0,
        "duration_ms": 3,
        "cost": None,
    }
    path = usage_store_path(JANUARY)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(json.dumps(old) + "\n")

    (record,) = read_records()

    assert record.model == "old-model"
    assert record.tool_counts == {}
    assert record.tool_errors == {}


def test_a_malformed_tool_map_keeps_the_run_and_drops_the_detail(usage_dir):
    record_usage(RunUsage(input_tokens=10), model="m", when=JANUARY)
    path = usage_store_path(JANUARY)
    line = json.loads(open(path, encoding="utf-8").read())
    line["tool_counts"] = {"Read": "many", "Shell": 2, "x": True}
    line["tool_errors"] = ["not", "a", "map"]
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(json.dumps(line) + "\n")

    (record,) = read_records()

    assert record.input_tokens == 10
    assert record.tool_counts == {"Shell": 2}
    assert record.tool_errors == {}


def test_the_record_holds_tool_names_but_no_arguments(usage_dir):
    calls, errors = count_tool_calls(_round())
    record_usage(
        RunUsage(input_tokens=1),
        model="m",
        when=JANUARY,
        tool_counts=calls,
        tool_errors=errors,
    )

    text = open(usage_store_path(JANUARY), encoding="utf-8").read()

    assert "Read" in text
    for leaked in ("/secret/plan.txt", "hunter2", "file body", "bad arguments"):
        assert leaked not in text


def _fake_run_from(result):
    async def fake_run(*args, **kwargs):
        handler = kwargs.pop("event_stream_handler", None)
        seen = []

        async def events():
            yield AgentRunResultEvent(result=result)
            seen.append(result)

        if handler is not None:
            await handler(MagicMock(), events())
        return seen[0] if seen else None

    return fake_run


@pytest.mark.asyncio
async def test_the_runner_records_a_rounds_tool_calls_once(usage_dir):
    """The seam is the end of a round: its own messages already hold every call."""
    result = MagicMock()
    result.output = "done"
    result.all_messages.return_value = []
    result.new_messages.return_value = _round()
    result.usage = RunUsage(input_tokens=120, requests=1, tool_calls=3)
    result.response.model_name = "test-model"
    agent = MagicMock()
    agent.run = _fake_run_from(result)

    await run_agent(agent=agent, message="Hi", message_history=[], limiter=LLMLimiter())

    (record,) = read_records()
    assert record.tool_counts == {"Read": 2, "Shell": 1}
    assert record.tool_errors == {"Read": 1, "Shell": 1}


@pytest.mark.asyncio
async def test_the_runner_records_a_refused_tool_name_as_a_failure(usage_dir):
    """A round that called a name which does not exist reports one failure."""
    result = MagicMock()
    result.output = "done"
    result.all_messages.return_value = []
    result.new_messages.return_value = [
        ModelResponse(parts=[ToolCallPart("read_file", {"path": "x"}, "1")])
    ]
    result.usage = RunUsage(input_tokens=120, requests=1, tool_calls=1)
    result.response.model_name = "test-model"
    agent = MagicMock()
    agent.run = _fake_run_from(result)

    await run_agent(agent=agent, message="Hi", message_history=[], limiter=LLMLimiter())

    (record,) = read_records()
    assert record.tool_counts == {"read_file": 1}
    assert record.tool_errors == {"read_file": 1}


def test_a_deferred_round_names_the_calls_it_left_waiting():
    """The ids the round paused on, so the counter can tell silence from failure.

    `run_agent` cannot reach this through a mocked run — a deferred output sends
    it into the approval path and waits for a person — so the helper is pinned
    where the decision lives.
    """
    waiting = ToolCallPart("Shell", {"command": "ls"}, "7")
    approving = ToolCallPart("Write", {"path": "x"}, "8")

    ids = pending_tool_call_ids(
        DeferredToolRequests(calls=[waiting], approvals=[approving])
    )

    assert ids == {"7", "8"}
    assert pending_tool_call_ids("done") == set()


def test_an_auxiliary_run_held_for_approval_is_not_a_failure(usage_dir):
    """A hook's run stops the same way a round's does, and is read the same way."""
    waiting = ToolCallPart("Shell", {"command": "ls"}, "7")
    result = MagicMock()
    result.output = DeferredToolRequests(calls=[waiting])
    result.new_messages.return_value = [ModelResponse(parts=[waiting])]
    result.usage = RunUsage(input_tokens=40, requests=1, tool_calls=1)
    result.response.model_name = "test-model"

    record = record_agent_usage(result, component=COMPONENT_HOOK, when=JANUARY)

    assert record is not None
    assert record.tool_counts == {"Shell": 1}
    assert record.tool_errors == {}


@pytest.mark.asyncio
async def test_the_runner_counts_an_answer_as_no_tool_call(usage_dir):
    """A round that only replies has no tool call, and its row says so plainly."""
    result = MagicMock()
    result.output = "done"
    result.all_messages.return_value = []
    result.new_messages.return_value = _round() + [
        ModelResponse(parts=[ToolCallPart("final_result", {"spoken": "hi"}, "9")]),
    ]
    # What the provider counts for this round: the three work calls it ran.
    result.usage = RunUsage(input_tokens=120, requests=1, tool_calls=3)
    result.response.model_name = "test-model"
    agent = MagicMock()
    agent.run = _fake_run_from(result)

    await run_agent(agent=agent, message="Hi", message_history=[], limiter=LLMLimiter())

    (record,) = read_records()
    assert "final_result" not in record.tool_counts
    assert record.tool_calls == 3
    assert record.tool_calls == sum(record.tool_counts.values())


@pytest.mark.asyncio
async def test_a_round_without_measurable_messages_keeps_the_providers_count(usage_dir):
    """No per-tool detail means unknown, not zero: the reported count survives."""
    result = MagicMock()
    result.output = "done"
    result.all_messages.return_value = []
    result.new_messages.return_value = ()  # not a list: nothing to read per tool
    result.usage = RunUsage(input_tokens=120, requests=1, tool_calls=3)
    result.response.model_name = "test-model"
    agent = MagicMock()
    agent.run = _fake_run_from(result)

    await run_agent(agent=agent, message="Hi", message_history=[], limiter=LLMLimiter())

    (record,) = read_records()
    assert record.tool_counts == {}
    assert record.tool_calls == 3


def test_an_auxiliary_run_writes_the_breakdown_a_round_writes(usage_dir):
    """A hook's run is written by `record_agent_usage`, never by the round
    writer, so the breakdown has to be read there too — otherwise the line
    carried the provider's `tool_calls` beside an empty `tool_counts`, and
    `/usage` published two numbers for one question."""
    result = MagicMock()
    result.new_messages.return_value = _round() + [
        ModelResponse(parts=[ToolCallPart("final_result", {"spoken": "hi"}, "9")]),
    ]
    result.usage = RunUsage(input_tokens=40, requests=1, tool_calls=3)
    result.response.model_name = "test-model"

    record = record_agent_usage(result, component=COMPONENT_HOOK, when=JANUARY)

    assert record is not None
    assert record.tool_counts == {"Read": 2, "Shell": 1}
    assert record.tool_errors == {"Read": 1, "Shell": 1}
    assert record.tool_calls == sum(record.tool_counts.values()) == 3


def test_an_auxiliary_run_without_measurable_messages_keeps_the_providers_count(
    usage_dir,
):
    """Same rule as a round's: a result that cannot hand over its messages
    leaves the reported count standing rather than writing zero."""
    result = MagicMock()
    result.new_messages.return_value = ()  # not a list: nothing to read per tool
    result.usage = RunUsage(input_tokens=40, requests=1, tool_calls=3)
    result.response.model_name = "test-model"

    record = record_agent_usage(result, component=COMPONENT_HOOK, when=JANUARY)

    assert record is not None
    assert record.tool_counts == {}
    assert record.tool_calls == 3
