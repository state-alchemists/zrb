"""The output tool is the answer, not a tool call the screen should announce.

pydantic-ai delivers a structured reply as a `final_result` call. Its arguments
are the reply's fields, so the transcript must not show a prepared-tool line, a
tool call, or its return; the answer is rendered when the run ends.
"""

from unittest.mock import MagicMock

from pydantic_ai.messages import ToolCallPart, ToolCallPartDelta, ToolReturnPart

from zrb.llm.contracts.util.spoken_reply import SpokenReply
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


def test_a_structured_body_is_rendered_at_the_run_result():
    """The output tool's parts are hidden while they stream, so the run result
    is where the body reaches the screen; skipping it would print usage over an
    empty answer."""
    print_fn = MagicMock()
    handler = StreamEventHandler(print_fn=print_fn)
    event = MagicMock()
    event.result.output = SpokenReply(
        spoken="The parser is fixed.", body="`_KEY_RE` detail.", emotion="happy"
    )
    usage = event.result.usage
    usage.requests = 1
    usage.tool_calls = 1
    usage.total_tokens = 10
    usage.input_tokens = 5
    usage.input_audio_tokens = 0
    usage.output_tokens = 5
    usage.output_audio_tokens = 0
    usage.cache_read_tokens = 0
    usage.cache_write_tokens = 0
    usage.details = {}

    handler.handle_run_result(event)

    printed = "".join(
        str(call.args[0]) for call in print_fn.call_args_list if call.args
    )
    assert "`_KEY_RE` detail." in printed


def test_a_body_that_names_a_marker_is_shown_as_it_was_written():
    """A structured body carries no block, so the marker splitter must not run
    over it: a body explaining the old format lost the tag on screen — "a reply
    used to open  and never close it" — while the transcript kept it."""
    print_fn = MagicMock()
    handler = StreamEventHandler(print_fn=print_fn)
    event = MagicMock()
    event.result.output = SpokenReply(
        spoken="Done.",
        body="A reply used to open <spoken> and never close it.",
    )
    usage = event.result.usage
    usage.requests = 1
    usage.tool_calls = 1
    usage.total_tokens = 10
    usage.input_tokens = 5
    usage.input_audio_tokens = 0
    usage.output_tokens = 5
    usage.output_audio_tokens = 0
    usage.cache_read_tokens = 0
    usage.cache_write_tokens = 0
    usage.details = {}

    handler.handle_run_result(event)

    printed = "".join(
        str(call.args[0]) for call in print_fn.call_args_list if call.args
    )
    assert "open <spoken> and never close it" in printed
