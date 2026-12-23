"""A request row says where its prompt stopped repeating the previous request.

A cache miss seconds after the previous request is either zrb sending a
different beginning or the provider losing the one it held. These tests pin the
comparison that tells the two apart, and that an old row without it still reads.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from pydantic_ai.messages import (
    InstructionPart,
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models import ModelRequestParameters
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.usage import RequestUsage

from zrb.config.config import CFG
from zrb.llm.contracts.shared.request_log import (
    REASON_OPENING,
    RequestRecord,
    read_requests,
    record_round_requests,
)
from zrb.llm.contracts.shared.request_log.prefix_change import (
    compare_requests,
    forget_requests,
    note_request,
    sign_request,
)
from zrb.llm.engine.agent.run.turn_cursor import TurnCursor

KEY = ("chat", "main_agent", "")


@pytest.fixture(autouse=True)
def _fresh_registry():
    forget_requests()
    yield
    forget_requests()


@pytest.fixture
def usage_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(CFG, "LLM_USAGE_DIR", str(tmp_path), raising=False)
    return tmp_path


def _tool(name: str, description: str = "Does a thing.", **kwargs) -> ToolDefinition:
    return ToolDefinition(
        name=name,
        description=description,
        parameters_json_schema={"type": "object", "properties": {}},
        **kwargs,
    )


def _parameters(tools=None, revealed=frozenset()) -> ModelRequestParameters:
    return ModelRequestParameters(
        function_tools=list(tools or [_tool("Read")]),
        revealed_tool_names=frozenset(revealed),
    )


def _conversation(prompt: str = "Read a.txt") -> list:
    return [
        ModelRequest(parts=[UserPromptPart(content=prompt)]),
        ModelResponse(parts=[ToolCallPart(tool_name="Read", args={"path": "a"})]),
        ModelRequest(parts=[ToolReturnPart(tool_name="Read", content="hello")]),
    ]


def test_the_first_request_of_a_conversation_has_nothing_to_compare():
    assert note_request(KEY, sign_request(_conversation(), _parameters())) is None


def test_an_extended_request_under_the_same_tools_changes_nothing():
    sent = _conversation()
    note_request(KEY, sign_request(sent[:1], _parameters()))

    assert note_request(KEY, sign_request(sent, _parameters())) == {}


def test_a_rewritten_early_message_is_named_by_its_index_and_shape():
    note_request(KEY, sign_request(_conversation("Read a.txt"), _parameters()))

    change = note_request(
        KEY, sign_request(_conversation("Read a.txt, please"), _parameters())
    )

    assert change == {
        "message": 0,
        "was": "request[user-prompt:10]",
        "now": "request[user-prompt:18]",
    }


def test_a_shorter_history_changes_where_it_ends():
    sent = _conversation()
    note_request(KEY, sign_request(sent, _parameters()))

    assert note_request(KEY, sign_request(sent[:1], _parameters())) == {
        "message": 1,
        "was": "response[tool-call]",
        "now": "(none)",
    }


def test_changed_instructions_are_reported():
    before = ModelRequestParameters(
        function_tools=[_tool("Read")],
        instruction_parts=[_instruction("Be brief.")],
    )
    after = ModelRequestParameters(
        function_tools=[_tool("Read")],
        instruction_parts=[_instruction("Be brief. Today is Tuesday.")],
    )

    sent = _conversation()

    change = compare_requests(sign_request(sent, before), sign_request(sent, after))

    assert change == {"instructions": True}


def test_a_switched_model_is_reported_on_an_unchanged_prompt():
    sent = _conversation()

    change = compare_requests(
        sign_request(sent, _parameters(), "model-a"),
        sign_request(sent, _parameters(), "model-b"),
    )

    assert change == {"model": True}


def test_a_revealed_tool_and_a_rewritten_description_are_reported():
    before = _parameters(
        tools=[_tool("Read"), _tool("search_tools", "Withheld: Deploy, Lint.")]
    )
    after = _parameters(
        tools=[
            _tool("Read"),
            _tool("search_tools", "Withheld: Lint."),
            _tool("Deploy"),
        ],
        revealed={"Deploy"},
    )

    sent = _conversation()

    change = compare_requests(sign_request(sent, before), sign_request(sent, after))

    assert change == {
        "tools_added": ["Deploy"],
        "tools_changed": ["search_tools"],
        "tools_revealed": ["Deploy"],
    }


def test_conversations_are_compared_only_with_themselves():
    note_request(("a", "main_agent", ""), sign_request(_conversation(), _parameters()))

    first_of_b = sign_request(_conversation("other"), _parameters())

    assert note_request(("b", "main_agent", ""), first_of_b) is None


def test_a_round_files_each_requests_change_on_its_row(usage_dir):
    cursor = TurnCursor(history=[])
    cursor.prefix_changes = [None, {}]

    record_round_requests(cursor, _round(), REASON_OPENING)

    first, second = read_requests()
    assert first.prefix_change is None
    assert second.prefix_change == {}
    assert cursor.prefix_changes == []


def test_changes_that_do_not_pair_with_the_requests_are_not_filed(usage_dir):
    cursor = TurnCursor(history=[])
    cursor.prefix_changes = [{"message": 0}]

    record_round_requests(cursor, _round(), REASON_OPENING)

    assert [row.prefix_change for row in read_requests()] == [None, None]


def test_a_row_written_before_the_field_existed_still_reads():
    row = RequestRecord.from_dict(
        {
            "timestamp": datetime(2026, 12, 1, tzinfo=timezone.utc).isoformat(),
            "model": "m",
            "session": "s",
            "component": "main_agent",
            "reason": "follow_up",
            "turn": "t",
            "index": 1,
            "input_tokens": 10,
            "output_tokens": 1,
            "cache_read_tokens": 0,
            "cache_write_tokens": 0,
            "reasoning_tokens": 0,
            "prompt_messages": 3,
            "prompt_hash": "abc",
        }
    )

    assert row.prefix_change is None
    assert RequestRecord.from_dict(row.to_dict()) == row


def _instruction(content: str) -> InstructionPart:
    return InstructionPart(content=content)


def _round() -> list:
    return [
        ModelRequest(parts=[UserPromptPart(content="Hi")]),
        ModelResponse(
            parts=[ToolCallPart(tool_name="read", args={})],
            usage=RequestUsage(input_tokens=100, output_tokens=5),
            model_name="test-model",
        ),
        ModelRequest(parts=[ToolReturnPart(tool_name="read", content="ok")]),
        ModelResponse(
            parts=[TextPart(content="done")],
            usage=RequestUsage(input_tokens=140, output_tokens=7),
            model_name="test-model",
        ),
    ]
