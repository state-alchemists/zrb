"""The output tool is the answer, not a tool call the screen should announce.

pydantic-ai delivers a structured reply as a `final_result` call. Its arguments
are the reply's fields, so the transcript must not show a prepared-tool line, a
tool call, or its return; the answer is rendered when the run ends.
"""

from unittest.mock import MagicMock

from pydantic_ai.messages import ToolCallPart, ToolCallPartDelta, ToolReturnPart

from zrb.llm.contracts.util.stream_response import StreamEventHandler


def _handler() -> tuple[StreamEventHandler, MagicMock]:
    print_fn = MagicMock()
    return StreamEventHandler(print_fn=print_fn), print_fn


def test_the_output_tool_s_start_is_not_a_tool_placeholder():
    handler, print_fn = _handler()
    event = MagicMock()
    event.index = 0
    event.part = ToolCallPart(tool_name="final_result", args={}, tool_call_id="f1")

    assert handler.handle_part_start(event) is True
    print_fn.assert_not_called()
    assert handler.was_tool_call_start is False


def test_the_output_tool_s_arguments_are_not_shown_while_they_stream():
    handler, print_fn = _handler()
    start = MagicMock()
    start.index = 0
    start.part = ToolCallPart(tool_name="final_result", args={}, tool_call_id="f1")
    handler.handle_part_start(start)
    delta = MagicMock()
    delta.index = 0
    delta.delta = ToolCallPartDelta(args_delta='{"spoken"')

    handler.handle_part_delta(delta)

    print_fn.assert_not_called()


def test_the_output_tool_call_is_not_announced_or_opened():
    print_fn = MagicMock()
    opened = MagicMock()
    handler = StreamEventHandler(print_fn=print_fn, on_tool_call_start=opened)
    event = MagicMock()
    event.part = ToolCallPart(tool_name="final_result", args={}, tool_call_id="f1")

    handler.handle_tool_call(event)

    opened.assert_not_called()
    print_fn.assert_not_called()
    assert handler.printed_tool_ids == set()


def test_the_output_tool_return_is_not_shown_and_opens_no_block():
    print_fn = MagicMock()
    ended = MagicMock()
    handler = StreamEventHandler(print_fn=print_fn, on_tool_call_end=ended)
    event = MagicMock()
    event.part = ToolReturnPart(
        tool_name="final_result", content="done", tool_call_id="f1"
    )

    handler.handle_tool_result(event)

    ended.assert_not_called()
    print_fn.assert_not_called()
