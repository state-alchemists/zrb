"""The malformed DelegateToAgent calls the usage logs hold fail precisely or run."""

import asyncio
import json
from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError
from pydantic_ai import Tool

from zrb.llm.capabilities.tool.delegate import create_delegate_to_agent_tool
from zrb.llm.capabilities.tool.delegate.fan_out import get_batch_spec_error
from zrb.llm.orchestration.subagent.manager.manager import SubAgentManager


@pytest.fixture
def delegate_tool():
    manager = MagicMock(spec=SubAgentManager)
    manager.scan.return_value = []
    return create_delegate_to_agent_tool(manager)


@pytest.fixture
def schema(delegate_tool):
    return Tool(delegate_tool, takes_ctx=False).function_schema


def _validate(schema, **arguments):
    return schema.validator.validate_json(json.dumps({"purpose": "p", **arguments}))


def test_non_goals_still_reads_as_an_array_of_strings_to_the_model(schema):
    non_goals = schema.json_schema["properties"]["non_goals"]
    assert non_goals["type"] == "array"
    assert non_goals["items"] == {"type": "string"}


def test_a_non_goals_array_sent_as_text_is_read_as_the_array(schema):
    validated = _validate(
        schema, agent_name="a", deliverable="d", task="t", non_goals='["x", "y"]'
    )
    assert validated["non_goals"] == ["x", "y"]


def test_an_unclosed_non_goals_string_keeps_its_array_and_loses_the_rest(schema):
    """The logged mistake: the quote around the array never closed."""
    swallowed = '["no new deps", "no config"], "task": "Repo /x. Read AGENTS.md."'
    validated = _validate(schema, agent_name="a", deliverable="d", non_goals=swallowed)
    assert validated["non_goals"] == ["no new deps", "no config"]
    assert validated["task"] == ""


def test_plain_text_non_goals_is_one_limit_and_blank_is_none(schema):
    one = _validate(schema, agent_name="a", non_goals="Do not touch the camera")
    assert one["non_goals"] == ["Do not touch the camera"]
    assert _validate(schema, agent_name="a", non_goals="  ")["non_goals"] == []


def test_a_broken_array_text_is_one_limit_rather_than_a_validation_dump(schema):
    validated = _validate(schema, agent_name="a", non_goals='["unterminated')
    assert validated["non_goals"] == ['["unterminated']


def test_a_non_goals_that_is_neither_text_nor_a_list_still_fails_validation(schema):
    with pytest.raises(ValidationError):
        _validate(schema, agent_name="a", non_goals=3)


def test_the_task_lost_to_a_swallowing_quote_is_named_in_the_error(delegate_tool):
    result = asyncio.run(
        delegate_tool(
            purpose="p", agent_name="a", deliverable="d", task="", non_goals=[]
        )
    )
    assert result.startswith("Error: missing required args: ['task']")
    assert "swallows the arguments after it" in result


def test_collecting_through_delegate_is_pointed_at_the_collector(delegate_tool):
    """Logged: `task="collect"` with the handle in additional_context."""
    result = asyncio.run(
        delegate_tool(
            purpose="p",
            task="collect",
            deliverable="collection",
            additional_context="handle: glad-arch-1700",
        )
    )
    assert "missing required args: ['agent_name']" in result
    assert "GetDelegationResult(handle)" in result


def test_a_batch_entry_with_text_non_goals_is_refused_by_index():
    entry = {"agent_name": "a", "deliverable": "d", "task": "t", "non_goals": "x"}
    error = get_batch_spec_error([entry | {"non_goals": []}, entry])
    assert error is not None
    assert "tasks[1].non_goals must be a list of strings, got str" in error
    assert "JSON array" in error


def test_a_batch_entry_with_a_non_string_non_goal_is_refused():
    entry = {"agent_name": "a", "deliverable": "d", "task": "t", "non_goals": [1]}
    assert "list of strings" in (get_batch_spec_error([entry]) or "")


def test_a_valid_batch_is_accepted():
    entry = {"agent_name": "a", "deliverable": "d", "task": "t", "non_goals": []}
    assert get_batch_spec_error([entry, entry | {"non_goals": ["x"]}]) is None
