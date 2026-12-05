"""The output tool's call in the run's history.

An `output_type` answer is a `final_result` call and its return, and the record
keeps that exchange: the call is what the model wrote. A validation retry answers
an invalid call by asking for the reply again; these pin that only the accepted
exchange survives into the stored history.
"""

from pydantic_ai import Agent
from pydantic_ai.messages import (
    ModelRequest,
    ModelResponse,
    TextPart,
    ThinkingPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models.test import TestModel

from zrb.llm.contracts.util.spoken_reply import SpokenReply
from zrb.llm.engine.agent.run.structured_output import (
    drop_rejected_output_calls,
    flatten_output_tool_calls,
)

ARGS = {"spoken": "Done.", "body": "Detail."}


def _call(call_id: str) -> ModelResponse:
    return ModelResponse(
        parts=[ToolCallPart(tool_name="final_result", args=ARGS, tool_call_id=call_id)]
    )


def _return(call_id: str) -> ModelRequest:
    return ModelRequest(
        parts=[
            ToolReturnPart(
                tool_name="final_result",
                content="Final result processed.",
                tool_call_id=call_id,
            )
        ]
    )


def _tool_names(messages: list) -> list:
    return [
        getattr(part, "tool_name", None)
        for message in messages
        for part in message.parts
    ]


def test_a_real_run_keeps_the_call_it_made():
    """The accepted exchange is what the model produced, so nothing is removed
    from the history a real run returns."""
    agent = Agent(TestModel(), output_type=SpokenReply, instructions="x")
    messages = agent.run_sync("hello").all_messages()

    kept = drop_rejected_output_calls(messages)

    assert kept == messages
    assert _tool_names(kept) == [None, "final_result", "final_result"]


def test_a_rejected_call_and_its_retry_return_are_removed():
    """pydantic-ai answers an invalid call with a return whose outcome is
    `retried`, asking for the reply again. Only the call holding an answer is
    the exchange a request can replay."""
    messages = [
        ModelRequest(parts=[UserPromptPart("hello")]),
        _call("bad"),
        ModelRequest(
            parts=[
                ToolReturnPart(
                    tool_name="final_result",
                    content="body is required",
                    tool_call_id="bad",
                    outcome="retried",
                )
            ]
        ),
        _call("ok"),
        _return("ok"),
    ]

    kept = drop_rejected_output_calls(messages)

    assert len(kept) == 3
    assert kept[0].parts[0].content == "hello"
    assert _tool_names(kept) == [None, "final_result", "final_result"]
    assert kept[1].parts[0].tool_call_id == "ok"


def test_a_call_no_return_answered_is_removed():
    """An interrupted call and the answer a run never finished: the record
    keeps no exchange a request cannot follow."""
    messages = [
        ModelRequest(parts=[UserPromptPart("hello")]),
        _call("lost"),
    ]

    kept = drop_rejected_output_calls(messages)

    assert len(kept) == 1
    assert kept[0].parts[0].content == "hello"


def test_an_earlier_turns_answer_is_left_alone():
    """Every stored turn keeps its own call, not only the last one: dropping the
    earlier exchange would delete the answer from the record it lives in."""
    messages = [
        ModelRequest(parts=[UserPromptPart("first")]),
        _call("f1"),
        _return("f1"),
        ModelRequest(parts=[UserPromptPart("second")]),
        _call("f2"),
        _return("f2"),
    ]

    kept = drop_rejected_output_calls(messages)

    assert kept == messages


def test_a_history_without_an_output_call_is_left_alone():
    messages = [
        ModelRequest(parts=[UserPromptPart("hello")]),
        ModelResponse(
            parts=[ToolCallPart(tool_name="Read", args={}, tool_call_id="r1")]
        ),
        ModelRequest(
            parts=[ToolReturnPart(tool_name="Read", content="ok", tool_call_id="r1")]
        ),
    ]

    assert drop_rejected_output_calls(messages) == messages


def test_a_message_left_with_only_a_rejected_call_is_dropped():
    """The invalid call is often alone in its response, and a message with no
    parts would be a request with nothing to say."""
    messages = [
        ModelRequest(parts=[UserPromptPart("hello")]),
        _call("bad"),
        _call("ok"),
        _return("ok"),
    ]

    kept = drop_rejected_output_calls(messages)

    assert len(kept) == 3
    assert isinstance(kept[1], ModelResponse)
    assert kept[1].parts[0].tool_call_id == "ok"


def test_a_rejected_call_with_thinking_drops_the_thinking_response_whole():
    """Leaving a thinking-only response behind lets `filter_nil_content` invent
    `TextPart('(tool call)')` and merge it into the accepted answer."""
    messages = [
        ModelRequest(parts=[UserPromptPart("hello")]),
        ModelResponse(
            parts=[
                ThinkingPart("drafting bad reply"),
                ToolCallPart(tool_name="final_result", args={}, tool_call_id="bad"),
            ]
        ),
        ModelRequest(
            parts=[
                ToolReturnPart(
                    tool_name="final_result",
                    content="body is required",
                    tool_call_id="bad",
                    outcome="retried",
                )
            ]
        ),
        _call("ok"),
        _return("ok"),
    ]

    kept = drop_rejected_output_calls(messages)

    assert len(kept) == 3
    assert isinstance(kept[1], ModelResponse)
    assert [type(p).__name__ for p in kept[1].parts] == ["ToolCallPart"]
    assert kept[1].parts[0].tool_call_id == "ok"


def test_flatten_output_tool_calls_renders_voice_exchanges_for_text_runs():
    """A text-only turn does not declare `final_result`, so stored voice calls
    flatten to rendered text while ordinary tool exchanges stay untouched."""
    messages = [
        ModelRequest(parts=[UserPromptPart("first")]),
        ModelResponse(
            parts=[
                ToolCallPart(tool_name="Read", args={"path": "a.py"}, tool_call_id="r1")
            ]
        ),
        ModelRequest(
            parts=[ToolReturnPart(tool_name="Read", content="code", tool_call_id="r1")]
        ),
        _call("f1"),
        ModelRequest(
            parts=[
                ToolReturnPart(
                    tool_name="final_result",
                    content="Final result processed.",
                    tool_call_id="f1",
                ),
                UserPromptPart("second"),
            ]
        ),
        ModelResponse(
            parts=[
                ToolCallPart(
                    tool_name="final_result",
                    args={"spoken": "", "body": "", "emotion": ""},
                    tool_call_id="f2",
                )
            ]
        ),
        _return("f2"),
    ]

    flattened = flatten_output_tool_calls(messages)

    assert _tool_names(flattened) == [None, "Read", "Read", None, None]
    assert isinstance(flattened[3], ModelResponse)
    assert flattened[3].parts == [TextPart("> Done.\n\n---\n\nDetail.")]
    assert isinstance(flattened[4], ModelRequest)
    assert [type(p).__name__ for p in flattened[4].parts] == ["UserPromptPart"]
    assert flattened[4].parts[0].content == "second"


def test_flatten_output_tool_calls_describes_malformed_output_calls():
    messages = [
        ModelRequest(parts=[UserPromptPart("hi")]),
        ModelResponse(
            parts=[
                ToolCallPart(
                    tool_name="final_result", args={"unexpected": 1}, tool_call_id="f1"
                )
            ]
        ),
        _return("f1"),
    ]

    flattened = flatten_output_tool_calls(messages)

    assert len(flattened) == 2
    assert flattened[1].parts == [TextPart('final_result({"unexpected": 1})')]
