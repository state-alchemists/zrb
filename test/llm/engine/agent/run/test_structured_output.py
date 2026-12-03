"""Rewriting pydantic-ai's output tool call into the answer zrb reads.

An `output_type` answer is a `final_result` call and its return in the run's
history, not text. The screen, replay and Stop hooks read a string, so the run
renders the answer and puts it back where the call was; these pin that shape,
including the tool rounds the turn made on the way there.
"""

from pydantic_ai import Agent
from pydantic_ai.messages import (
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models.test import TestModel

from zrb.llm.contracts.util.spoken_reply import SpokenReply
from zrb.llm.engine.agent.run.structured_output import replace_output_tool_messages


def test_the_output_call_and_its_return_become_one_text_answer():
    agent = Agent(TestModel(), output_type=SpokenReply, instructions="x")
    messages = agent.run_sync("hello").all_messages()

    normalized = replace_output_tool_messages(messages, "<spoken>Done.</spoken>")

    assert len(normalized) == 2
    assert isinstance(normalized[0], ModelRequest)
    assert isinstance(normalized[1], ModelResponse)
    assert normalized[1].parts == [TextPart("<spoken>Done.</spoken>")]
    assert not any(
        isinstance(part, (ToolCallPart, ToolReturnPart))
        and part.tool_name == "final_result"
        for message in normalized
        for part in message.parts
    )


def test_an_earlier_tool_round_survives_the_rewrite():
    messages = [
        ModelRequest(parts=[UserPromptPart("read it")]),
        ModelResponse(
            parts=[ToolCallPart(tool_name="Read", args={}, tool_call_id="r1")]
        ),
        ModelRequest(
            parts=[ToolReturnPart(tool_name="Read", content="ok", tool_call_id="r1")]
        ),
        ModelResponse(
            parts=[ToolCallPart(tool_name="final_result", args={}, tool_call_id="f1")]
        ),
        ModelRequest(
            parts=[
                ToolReturnPart(
                    tool_name="final_result", content="done", tool_call_id="f1"
                )
            ]
        ),
    ]

    normalized = replace_output_tool_messages(messages, "The answer.")

    assert len(normalized) == 4
    assert normalized[1].parts[0].tool_name == "Read"
    assert normalized[2].parts[0].tool_name == "Read"
    assert normalized[3].parts == [TextPart("The answer.")]


def test_a_history_without_the_output_call_is_left_alone():
    messages = [
        ModelRequest(parts=[UserPromptPart("hello")]),
        ModelResponse(parts=[TextPart("Hi.")]),
    ]

    assert replace_output_tool_messages(messages, "ignored") == messages


def test_a_message_after_the_output_return_does_not_keep_it():
    """The return is removed by its call id, not only when it is last: a
    provider may append a message after it, and a stale return would be an
    unmatched tool result in the persisted history."""
    messages = [
        ModelRequest(parts=[UserPromptPart("hello")]),
        ModelResponse(
            parts=[ToolCallPart(tool_name="final_result", args={}, tool_call_id="f1")]
        ),
        ModelRequest(
            parts=[
                ToolReturnPart(
                    tool_name="final_result", content="done", tool_call_id="f1"
                )
            ]
        ),
        ModelRequest(parts=[UserPromptPart("next")]),
    ]

    normalized = replace_output_tool_messages(messages, "The answer.")

    assert len(normalized) == 3
    assert normalized[1].parts == [TextPart("The answer.")]
    assert isinstance(normalized[2], ModelRequest)
    assert normalized[2].parts[0].content == "next"


def test_a_validation_retry_leaves_no_earlier_output_call():
    """pydantic-ai answers a bad field with a retry: an invalid `final_result`
    call and its error return sit before the accepted one. Both attempts must
    leave the history, or an orphaned output exchange follows the answer."""
    messages = [
        ModelRequest(parts=[UserPromptPart("hello")]),
        ModelResponse(
            parts=[ToolCallPart(tool_name="final_result", args={}, tool_call_id="bad")]
        ),
        ModelRequest(
            parts=[
                ToolReturnPart(
                    tool_name="final_result", content="invalid", tool_call_id="bad"
                )
            ]
        ),
        ModelResponse(
            parts=[ToolCallPart(tool_name="final_result", args={}, tool_call_id="ok")]
        ),
        ModelRequest(
            parts=[
                ToolReturnPart(
                    tool_name="final_result", content="done", tool_call_id="ok"
                )
            ]
        ),
    ]

    normalized = replace_output_tool_messages(messages, "The answer.")

    assert len(normalized) == 2
    assert normalized[0].parts[0].content == "hello"
    assert normalized[1].parts == [TextPart("The answer.")]
    assert not any(
        isinstance(part, (ToolCallPart, ToolReturnPart))
        and part.tool_name == "final_result"
        for message in normalized
        for part in message.parts
    )
