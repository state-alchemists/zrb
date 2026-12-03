"""A response the output shape rejected is replaced, not kept.

A voice turn answers through the `final_result` tool. When the model writes
prose instead, the run re-asks and the draft that response wrote is not the
turn's answer; these tests pin what the screen does with it, and where a part
index of zero is a new response rather than a part re-emitted inside one.
"""

from unittest.mock import MagicMock

from zrb.llm.contracts.util.stream_response import StreamEventHandler


class TestRejectedDraft:
    def test_a_draft_a_new_response_replaces_folds_instead_of_settling(self):
        """A reply the output shape rejected is not the turn's answer.

        The run asks the model again, and the retry's own first part opens a
        new response. The prose of the response it replaced is handed to the
        placeholder, not settled — settling it drew the same answer twice.
        """
        print_fn = MagicMock()
        on_collapse = MagicMock()
        on_settle = MagicMock()
        handler = StreamEventHandler(
            print_fn=print_fn, on_text_collapse=on_collapse, on_text_settle=on_settle
        )
        from pydantic_ai.messages import TextPart, ThinkingPart

        draft = MagicMock()
        draft.index = 0
        draft.part = TextPart(content="It is closed, and the branch is kept.")
        handler.handle_part_start(draft)

        retry = MagicMock()
        retry.index = 0
        retry.part = ThinkingPart(content="Emit the answer tool with that content.")
        handler.handle_part_start(retry)

        on_settle.assert_not_called()
        on_collapse.assert_called_once()
        collapsed_text, full = on_collapse.call_args[0]
        assert "💬 Response" in collapsed_text
        assert "the branch is kept" in full

    def test_a_re_emitted_tool_call_at_index_zero_does_not_fold_the_text(self):
        """pydantic-ai restarts a part index it already streamed when a call's
        arguments finish before its name arrives. That is one response, not a
        new one, and the prose around it is commentary the reader keeps.

        The shape it has on the wire is the arguments arriving first: the delta
        is what says this part start is the same call, not a new response.
        """
        print_fn = MagicMock()
        on_collapse = MagicMock()
        on_settle = MagicMock()
        handler = StreamEventHandler(
            print_fn=print_fn, on_text_collapse=on_collapse, on_text_settle=on_settle
        )
        from pydantic_ai import ToolCallPart, ToolCallPartDelta
        from pydantic_ai.messages import TextPart

        text_event = MagicMock()
        text_event.index = 1
        text_event.part = TextPart(content="Looking into it.")
        handler.handle_part_start(text_event)

        arguments_event = MagicMock()
        arguments_event.index = 0
        arguments_event.delta = ToolCallPartDelta(args_delta='{"path":')
        handler.handle_part_delta(arguments_event)

        upgrade_event = MagicMock()
        upgrade_event.index = 0
        upgrade_event.part = ToolCallPart(tool_name="t", args={}, tool_call_id="1")
        handler.handle_part_start(upgrade_event)

        on_settle.assert_called_once_with("Looking into it.")
        on_collapse.assert_not_called()

    def test_a_retry_that_opens_with_the_output_call_folds_the_draft(self):
        """A retry's first part can be the `final_result` call itself, with its
        name in the first chunk — no arguments were streamed before it, so an
        index-zero start there is a new response, and the draft it replaced is
        not a second answer."""
        print_fn = MagicMock()
        on_collapse = MagicMock()
        on_settle = MagicMock()
        handler = StreamEventHandler(
            print_fn=print_fn, on_text_collapse=on_collapse, on_text_settle=on_settle
        )
        from pydantic_ai import ToolCallPart
        from pydantic_ai.messages import TextPart

        draft = MagicMock()
        draft.index = 0
        draft.part = TextPart(content="It is closed, and the branch is kept.")
        handler.handle_part_start(draft)

        retry = MagicMock()
        retry.index = 0
        retry.part = ToolCallPart(tool_name="final_result", args={}, tool_call_id="f1")
        handler.handle_part_start(retry)

        on_settle.assert_not_called()
        on_collapse.assert_called_once()
        collapsed_text, full = on_collapse.call_args[0]
        assert "💬 Response" in collapsed_text
        assert "the branch is kept" in full

    def test_prose_before_a_tool_call_still_settles_across_responses(self):
        """A part index of zero opens a response, but a tool call still ends
        the prose before it, and that prose stays readable."""
        print_fn = MagicMock()
        on_collapse = MagicMock()
        on_settle = MagicMock()
        handler = StreamEventHandler(
            print_fn=print_fn, on_text_collapse=on_collapse, on_text_settle=on_settle
        )
        from pydantic_ai import ToolCallPart
        from pydantic_ai.messages import TextPart

        text_event = MagicMock()
        text_event.index = 0
        text_event.part = TextPart(content="Reading the file first.")
        handler.handle_part_start(text_event)

        tool_event = MagicMock()
        tool_event.index = 1
        tool_event.part = ToolCallPart(tool_name="t", args={}, tool_call_id="1")
        handler.handle_part_start(tool_event)

        on_settle.assert_called_once_with("Reading the file first.")
        on_collapse.assert_not_called()
