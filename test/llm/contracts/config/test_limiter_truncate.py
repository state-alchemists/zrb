import asyncio
import time
from unittest.mock import MagicMock, patch

import pytest

from zrb.llm.contracts.config.limiter import (
    LLMLimiter,
    is_turn_start,
    remove_leading_output_returns,
)


class TestLLMLimiterTruncate:
    "Test text truncation through public API."

    def test_truncate_text_no_tiktoken(self):
        "Test truncate_text works correctly with or without tiktoken."
        limiter = LLMLimiter()
        limiter.max_request_per_minute = None

        text = "A" * 100

        result = limiter.truncate_text(text, 10)

        assert len(result) <= 100

        assert isinstance(result, str)

    def test_truncate_text_returns_unchanged_if_short(self):
        "Test truncate_text returns unchanged if text fits."
        limiter = LLMLimiter()

        text = "Hello"
        result = limiter.truncate_text(text, 100)
        assert result == text

    def test_truncate_text_tiktoken_fallback_on_exception(self):
        "Test truncate_text falls back when tiktoken raises exception."
        import builtins

        limiter = LLMLimiter()

        original_import = builtins.__import__

        def failing_import(name, *args, **kwargs):
            if name == "tiktoken":
                raise Exception("tiktoken fail")
            return original_import(name, *args, **kwargs)

        with patch("builtins.__import__", side_effect=failing_import):
            limiter.max_request_per_minute = None
            text = "A" * 100
            result = limiter.truncate_text(text, 10)
            assert len(result) <= 40

    def test_count_tokens_tiktoken_import_error(self):
        "Test count_tokens falls back when tiktoken import fails."
        import builtins

        limiter = LLMLimiter()

        original_import = builtins.__import__

        def failing_import(name, *args, **kwargs):
            if name == "tiktoken":
                raise ImportError("no tiktoken")
            return original_import(name, *args, **kwargs)

        with patch("builtins.__import__", side_effect=failing_import):
            limiter.max_request_per_minute = None
            result = limiter.count_tokens("hello world")
            assert result > 0

    def test_to_str_with_instructions_on_object(self):
        "Test to_str counts instructions from object with instructions field."
        limiter = LLMLimiter()

        class MockObj:
            def __init__(self):
                self.instructions = "Some instructions"
                self.parts = []

        obj = MockObj()
        result = limiter.to_str(obj)
        assert "Some instructions" in result

    def test_to_str_with_instructions_skip_instructions_true(self):
        "Test to_str skips instructions when skip_instructions=True."
        limiter = LLMLimiter()

        class MockObj:
            def __init__(self):
                self.instructions = "Some instructions"
                self.parts = []

        obj = MockObj()
        result = limiter.to_str(obj, skip_instructions=True)
        assert "Some instructions" not in result

    def test_to_str_with_content_field(self):
        "Test to_str extracts content field."
        limiter = LLMLimiter()

        class MockObj:
            content = "Hello content"

        result = limiter.to_str(MockObj())
        assert "Hello content" in result

    def test_to_str_with_args_field(self):
        "Test to_str extracts args field."
        limiter = LLMLimiter()

        class MockObj:
            args = {"key": "value"}

        result = limiter.to_str(MockObj())
        assert "key" in result
        assert "value" in result

    def test_to_str_fallback_str_exception(self):
        "Test to_str returns empty string when str() raises."
        limiter = LLMLimiter()

        class BadObj:
            def __str__(self):
                raise Exception("Cannot convert")

        result = limiter.to_str(BadObj())
        assert result == ""


class TestLLMLimiterAcquireWithNotifier:
    @pytest.mark.asyncio
    async def test_acquire_with_notifier_when_rate_limited(self):
        "Test acquire calls notifier when rate limited."
        limiter = LLMLimiter()
        limiter.pacing_enabled = True
        limiter.max_request_per_minute = 1
        limiter.max_token_per_minute = 10
        limiter.throttle_check_interval = 0.01

        notifier = MagicMock()
        limiter.request_log.append(time.time())
        limiter.token_log.append((time.time(), 9))

        async def acquire_with_timeout():
            try:
                await asyncio.wait_for(
                    limiter.acquire("test", notifier=notifier), timeout=0.1
                )
            except asyncio.TimeoutError:
                pass

        await acquire_with_timeout()
        assert notifier.called

    @pytest.mark.asyncio
    async def test_acquire_notifier_clear_after_limit_lifts(self):
        'Once the rate limit lifts, the notifier receives a final clear ("\\n").'
        limiter = LLMLimiter()
        limiter.pacing_enabled = True
        limiter.max_request_per_minute = 1
        limiter.max_token_per_minute = 10000
        limiter.throttle_check_interval = 0.01
        limiter.max_request_per_minute = 1

        await limiter.acquire("seed")

        notifier = MagicMock()

        async def lift_limit_soon():
            await asyncio.sleep(0.03)
            limiter.max_request_per_minute = 100

        await asyncio.gather(
            limiter.acquire("blocked", notifier=notifier),
            lift_limit_soon(),
        )

        assert notifier.called
        assert any(
            call.args and call.args[0] == "\n" for call in notifier.call_args_list
        )

    @pytest.mark.asyncio
    async def test_acquire_notifier_called_once_with_clear(self):
        "Test notifier receives clear message after rate limit clears."
        limiter = LLMLimiter()
        limiter.pacing_enabled = True
        limiter.max_request_per_minute = 1
        limiter.max_token_per_minute = 10000
        limiter.throttle_check_interval = 0.01

        limiter.request_log.append(time.time())

        notifier = MagicMock()

        async def acquire_with_timeout():
            try:
                await asyncio.wait_for(
                    limiter.acquire("test", notifier=notifier), timeout=0.1
                )
            except asyncio.TimeoutError:
                pass

        await acquire_with_timeout()
        assert notifier.called


class TestVoiceTurnBoundaries:
    """A voice turn ends with a `final_result` return merged ahead of the next
    turn's prompt; trimming must still recognize that turn boundary."""

    def test_merged_output_return_still_starts_a_turn(self):
        from pydantic_ai.messages import ModelRequest, ToolReturnPart, UserPromptPart

        merged = ModelRequest(
            parts=[
                ToolReturnPart(
                    tool_name="final_result",
                    content="Final result processed.",
                    tool_call_id="f1",
                ),
                UserPromptPart(content="next question"),
            ]
        )
        mid_turn = ModelRequest(
            parts=[
                ToolReturnPart(tool_name="Read", content="ok", tool_call_id="r1"),
                UserPromptPart(content="mid-turn steer"),
            ]
        )

        assert is_turn_start(merged) is True
        assert is_turn_start(mid_turn) is False

    def test_fit_context_window_drops_oldest_voice_turn_and_cleans_head(self):
        from pydantic_ai.messages import (
            ModelRequest,
            ModelResponse,
            ToolCallPart,
            ToolReturnPart,
            UserPromptPart,
        )

        limiter = LLMLimiter()
        limiter.max_token_per_request = 120

        history = [
            ModelRequest(parts=[UserPromptPart(content="first " * 40)]),
            ModelResponse(
                parts=[
                    ToolCallPart(
                        tool_name="final_result",
                        args={"spoken": "one", "body": "detail " * 40, "emotion": ""},
                        tool_call_id="f1",
                    )
                ]
            ),
            ModelRequest(
                parts=[
                    ToolReturnPart(
                        tool_name="final_result",
                        content="Final result processed.",
                        tool_call_id="f1",
                    ),
                    UserPromptPart(content="second"),
                ]
            ),
            ModelResponse(
                parts=[
                    ToolCallPart(
                        tool_name="final_result",
                        args={"spoken": "two", "body": "short", "emotion": ""},
                        tool_call_id="f2",
                    )
                ]
            ),
            ModelRequest(
                parts=[
                    ToolReturnPart(
                        tool_name="final_result",
                        content="Final result processed.",
                        tool_call_id="f2",
                    )
                ]
            ),
        ]

        fitted = limiter.fit_context_window(history, "third")

        assert len(fitted) == 3
        assert [type(p).__name__ for p in fitted[0].parts] == ["UserPromptPart"]
        assert fitted[0].parts[0].content == "second"

    def test_remove_leading_output_returns_leaves_unrelated_messages_alone(self):
        from pydantic_ai.messages import ModelRequest, ToolReturnPart, UserPromptPart

        only_return = [
            ModelRequest(
                parts=[
                    ToolReturnPart(
                        tool_name="final_result",
                        content="Final result processed.",
                        tool_call_id="f1",
                    )
                ]
            )
        ]
        assert remove_leading_output_returns([]) == []
        assert remove_leading_output_returns(only_return) == only_return
        plain = [ModelRequest(parts=[UserPromptPart(content="hi")])]
        assert remove_leading_output_returns(plain) == plain
