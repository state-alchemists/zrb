"Tests for the history_formatter module."

from datetime import datetime

from pydantic_ai.messages import (
    ModelRequest,
    ModelResponse,
    RetryFeedbackPart,
    RetryInfo,
    SystemPromptPart,
    TextPart,
    ThinkingPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)

from zrb.llm.contracts.util.history_formatter import (
    extract_last_response_text,
    format_args,
    format_history_as_text,
    format_timestamp,
    indent_lines,
    truncate,
)


class TestFormatHistoryAsText:
    "Test ``format_history_as_text``."

    def test_empty_history(self):
        "Formats an empty history."
        result = format_history_as_text([])
        assert "Empty conversation history" in result

    def test_single_user_message(self):
        "Formats a user message."
        messages = [
            ModelRequest(parts=[UserPromptPart(content="Hello, world!")]),
        ]
        result = format_history_as_text(messages)
        assert "💬" in result
        assert "Hello, world!" in result

    def test_single_assistant_response(self):
        "Formats an assistant response."
        messages = [
            ModelResponse(parts=[TextPart(content="Hello! How can I help?")]),
        ]
        result = format_history_as_text(messages)
        assert "🤖" in result
        assert "Hello! How can I help?" in result

    def test_conversation_flow(self):
        "Test formatting a back-and-forth conversation."
        messages = [
            ModelRequest(parts=[UserPromptPart(content="What is Python?")]),
            ModelResponse(
                parts=[TextPart(content="Python is a programming language.")]
            ),
            ModelRequest(parts=[UserPromptPart(content="Thank you!")]),
            ModelResponse(parts=[TextPart(content="You're welcome!")]),
        ]
        result = format_history_as_text(messages)

        assert "💬" in result
        assert "What is Python?" in result
        assert "🤖" in result
        assert "Python is a programming language." in result
        assert "Thank you!" in result
        assert "You're welcome!" in result

    def test_tool_call_formatting(self):
        "Test formatting tool calls."
        messages = [
            ModelRequest(parts=[UserPromptPart(content="List files")]),
            ModelResponse(
                parts=[ToolCallPart(tool_name="list_files", args={"path": "."})]
            ),
        ]
        result = format_history_as_text(messages)

        assert "🧰" in result
        assert "list_files" in result

    def test_tool_return_formatting(self):
        "Test formatting tool returns."
        messages = [
            ModelRequest(
                parts=[
                    ToolReturnPart(
                        tool_name="list_files",
                        content="file1.py\nfile2.py",
                        outcome="success",
                    ),
                    UserPromptPart(content="What about .txt files?"),
                ]
            ),
            ModelResponse(parts=[TextPart(content="Here are .txt files:")]),
        ]
        result = format_history_as_text(messages)

        assert "🔠" in result
        assert "list_files" in result
        assert "file1.py" in result

    def test_system_prompt_formatting(self):
        "Test formatting system prompts."
        messages = [
            ModelRequest(
                parts=[
                    SystemPromptPart(content="You are a helpful assistant."),
                    UserPromptPart(content="Hi!"),
                ]
            ),
        ]
        result = format_history_as_text(messages)

        assert "System Prompt" in result
        assert "You are a helpful assistant." in result

    def test_thinking_part_formatting(self):
        "Test formatting thinking parts."
        messages = [
            ModelResponse(
                parts=[
                    ThinkingPart(content="Let me think about this..."),
                    TextPart(content="Here's my answer."),
                ]
            ),
        ]
        result = format_history_as_text(messages)

        assert "Thinking" in result
        assert "Let me think about this..." in result

    def test_max_length_truncation(self):
        "Test that output is truncated at max_length."
        long_content = "x" * 1000
        messages = [
            ModelRequest(parts=[UserPromptPart(content=long_content)]),
        ]

        result = format_history_as_text(messages, max_length=100)
        assert len(result) <= 150
        assert "truncated" in result

    def test_full_disables_overall_truncation(self):
        "full=True emits the whole transcript with no overall length cap."
        long_content = "x" * 1000
        messages = [
            ModelRequest(parts=[UserPromptPart(content=long_content)]),
        ]

        result = format_history_as_text(messages, max_length=100, full=True)
        assert "truncated" not in result
        assert long_content in result

    def test_full_disables_per_message_truncation(self):
        "full=True keeps a >500-char user prompt intact (no per-part cap)."
        long_content = "y" * 800
        messages = [ModelRequest(parts=[UserPromptPart(content=long_content)])]

        truncated = format_history_as_text(messages)
        full = format_history_as_text(messages, full=True)

        assert long_content not in truncated
        assert long_content in full

    def test_multiline_content(self):
        "Test formatting multiline content."
        messages = [
            ModelRequest(parts=[UserPromptPart(content="Line 1\nLine 2\nLine 3")]),
        ]
        result = format_history_as_text(messages)

        assert "Line 1" in result
        assert "Line 2" in result
        assert "Line 3" in result

    def test_model_name_display(self):
        "Test that model name is displayed in response."
        messages = [
            ModelResponse(parts=[TextPart(content="Hello!")], model_name="gpt-4"),
        ]
        result = format_history_as_text(messages)

        assert "Model:" in result
        assert "gpt-4" in result


class TestExtractLastResponseText:
    "Test ``extract_last_response_text``."

    def test_empty(self):
        assert extract_last_response_text([]) == ""

    def test_returns_latest_response_text(self):
        messages = [
            ModelResponse(parts=[TextPart(content="first")]),
            ModelRequest(parts=[UserPromptPart(content="hi")]),
            ModelResponse(parts=[TextPart(content="latest")]),
        ]
        assert extract_last_response_text(messages) == "latest"

    def test_skips_tool_call_only_response(self):
        "A trailing tool-call-only response is skipped for the last text."
        messages = [
            ModelResponse(parts=[TextPart(content="answer")]),
            ModelResponse(
                parts=[ToolCallPart(tool_name="t", args={}, tool_call_id="1")]
            ),
        ]
        assert extract_last_response_text(messages) == "answer"

    def test_no_response_messages(self):
        messages = [ModelRequest(parts=[UserPromptPart(content="hi")])]
        assert extract_last_response_text(messages) == ""


class TestFormatTimestamp:
    "Test ``format_timestamp``."

    def test_none_timestamp(self):
        "Test with None timestamp."
        assert format_timestamp(None) == ""

    def test_datetime_object(self):
        "Test with datetime object."
        dt = datetime(2024, 1, 15, 10, 30, 45)
        result = format_timestamp(dt)
        assert "10:30" in result

    def test_iso_string_timestamp(self):
        "Test with ISO string timestamp."
        iso_string = "2024-01-15T10:30:45Z"
        result = format_timestamp(iso_string)
        assert "10:30" in result


class TestFormatArgs:
    "Test ``format_args``."

    def test_none_args(self):
        "Test with None args."
        assert format_args(None) == "{}"

    def test_string_args(self):
        "Test with string args."
        result = format_args("raw string")

        assert "raw" in result

    def test_dict_args(self):
        "Test with dict args."
        args = {"path": ".", "recursive": True}
        result = format_args(args)
        assert "path" in result
        assert "recursive" in result


class TestIndentLines:
    "Test ``indent_lines``."

    def test_single_line(self):
        "Test indenting a single line."
        lines = indent_lines("Hello", indent=2)
        assert lines == ["  Hello"]

    def test_multiline(self):
        "Test indenting multiple lines."
        lines = indent_lines("Line 1\nLine 2", indent=4)
        assert lines == ["    Line 1", "    Line 2"]

    def test_max_lines_truncation(self):
        "Test that content is truncated at max_lines."
        content = "\n".join([f"Line {i}" for i in range(100)])
        lines = indent_lines(content, indent=0, max_lines=10)
        assert len(lines) == 11
        assert "more lines" in lines[-1]


class TestTruncate:
    "Test ``truncate``."

    def test_short_text(self):
        "Test with short text."
        assert truncate("Hello", max_length=10) == "Hello"

    def test_long_text(self):
        "Test with long text."
        result = truncate("Hello World This is a Long Text", max_length=15)
        assert len(result) == 15
        assert result.endswith("...")


def test_a_retried_tool_return_shows_the_tool_name():
    """A retried call is a `ToolReturnPart` with `outcome='retried'`, and it is
    rendered as the retry it was, not as an error."""
    messages = [
        ModelRequest(
            parts=[
                ToolReturnPart(
                    tool_name="my_tool",
                    content="Please retry the call",
                    tool_call_id="c1",
                    outcome="retried",
                ),
            ]
        ),
    ]
    result = format_history_as_text(messages)

    assert "🔄" in result
    assert "my_tool" in result
    assert "Please retry the call" in result


def test_retry_feedback_without_a_tool_call_formats():
    "A tool-less retry is `RetryFeedbackPart`, and still formats."
    messages = [
        ModelRequest(
            parts=[
                RetryFeedbackPart(
                    content="Generic retry", retry=RetryInfo(cause="model_retry")
                ),
            ]
        ),
    ]
    result = format_history_as_text(messages)
    assert "Retry Prompt" in result
    assert "Generic retry" in result


def test_system_prompt_part_with_dynamic_ref():
    "SystemPromptPart with dynamic_ref attribute should show the ref (line 102)."
    part = SystemPromptPart(content="Injected system content")

    object.__setattr__(part, "dynamic_ref", "my-ref-func")

    messages = [ModelRequest(parts=[part])]
    result = format_history_as_text(messages)
    assert "System Prompt" in result
    assert "my-ref-func" in result


def test_tool_return_resolved_from_pending_calls():
    "ToolReturnPart with no tool_name but matching pending call_id (lines 201-202)."
    from unittest.mock import MagicMock

    call_part = ToolCallPart(tool_name="search_tool", args={}, tool_call_id="tc-99")

    return_part = MagicMock()
    return_part.part_kind = "tool-return"
    return_part.tool_name = None
    return_part.tool_call_id = "tc-99"
    return_part.content = "results here"
    return_part.outcome = "success"

    request_msg = MagicMock()
    request_msg.kind = "request"
    request_msg.timestamp = None
    request_msg.parts = [return_part]

    messages = [
        ModelResponse(parts=[call_part], timestamp=datetime.now()),
        request_msg,
    ]
    result = format_history_as_text(messages)

    assert "search_tool" in result
    assert "🔠" in result


def test_tool_return_unknown_when_no_name_and_no_matching_call():
    """ToolReturnPart with no tool_name and no matching call_id → 'unknown' (line 204)."""
    from unittest.mock import MagicMock

    part = MagicMock()
    part.part_kind = "tool-return"
    part.tool_name = None
    part.tool_call_id = "nonexistent-id"
    part.content = "some result"
    part.outcome = "success"

    msg = MagicMock()
    msg.kind = "request"
    msg.timestamp = None
    msg.parts = [part]

    result = format_history_as_text([msg])
    assert "unknown" in result
    assert "🔠" in result


def testformat_args_empty_string():
    "Empty string arg returns '{}' (line 256)."
    assert format_args("") == "{}"


def testformat_args_null_string():
    "'null' JSON string returns '{}' (line 256)."
    assert format_args("null") == "{}"


def testformat_args_valid_json_dict_string():
    "Valid JSON dict string is parsed and returned (lines 259-260)."
    result = format_args('{"key": "val"}')
    assert "key" in result
    assert "val" in result


def testformat_args_dict_with_dummy_key():
    "Dict containing 'dummy' key has it filtered out (line 267)."
    result = format_args({"real": "value", "dummy": "ignored"})
    assert "real" in result
    assert "dummy" not in result


def testformat_args_dict_with_long_string_value():
    "Dict with a long string value gets the value truncated (line 277)."
    long_val = "a" * 100
    result = format_args({"key": long_val})
    assert "key" in result

    assert "..." in result


def testformat_timestamp_non_string_non_datetime():
    "Non-string, non-datetime (e.g. int) returns '' (line 307)."
    assert format_timestamp(12345) == ""


def testformat_timestamp_invalid_iso_string():
    "Invalid ISO string returns '' (lines 310-311)."
    assert format_timestamp("not-a-date") == ""


def test_user_prompt_with_image_url():
    "A multimodal user turn renders the image as a bracketed label."
    from pydantic_ai.messages import ImageUrl

    messages = [
        ModelRequest(
            parts=[
                UserPromptPart(content=["Look at this", ImageUrl(url="http://x/y.png")])
            ]
        ),
    ]
    result = format_history_as_text(messages)
    assert "Look at this" in result
    assert "[Image URL: http://x/y.png]" in result


def test_user_prompt_with_binary_content():
    "Binary content in a multimodal turn renders its media type, not a raw repr."
    from pydantic_ai.messages import BinaryContent

    messages = [
        ModelRequest(
            parts=[
                UserPromptPart(
                    content=[BinaryContent(data=b"abc", media_type="audio/wav")]
                )
            ]
        ),
    ]
    result = format_history_as_text(messages)
    assert "[Binary Content: audio/wav]" in result


def test_extract_last_response_text_renders_stored_voice_call():
    """Resumed voice sessions keep answers as `final_result` tool calls; export
    recovers the rendered answer rather than an earlier text reply or empty."""
    messages = [
        ModelResponse(parts=[TextPart(content="older text answer")]),
        ModelResponse(
            parts=[
                ToolCallPart(
                    tool_name="final_result",
                    args={"spoken": "Done.", "body": "Detail."},
                    tool_call_id="f1",
                )
            ]
        ),
    ]
    assert extract_last_response_text(messages) == "> Done.\n\n---\n\nDetail."
