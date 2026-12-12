from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pydantic_ai.messages import ModelRequest, ModelResponse, TextPart, UserPromptPart

from zrb.llm.engine.summarizer import message_to_text, summarize_history


class MockLimiter:
    def count_tokens(self, content):
        if isinstance(content, str):
            return len(content)
        if isinstance(content, list):
            return sum(self.count_tokens(m) for m in content)
        if hasattr(content, "parts"):
            return sum(
                self.count_tokens(p.content)
                for p in content.parts
                if hasattr(p, "content")
            )

        return 1000

    def truncate_text(self, text, limit):
        return text[:limit]


def test_model_request_to_text_media_parts():
    "Test model_request_to_text with various media parts."
    from pydantic_ai.messages import (
        AudioUrl,
        BinaryContent,
        DocumentUrl,
        ImageUrl,
        ModelRequest,
        UserPromptPart,
        VideoUrl,
    )

    parts = [
        UserPromptPart(
            content=[
                ImageUrl(url="http://img"),
                BinaryContent(data=b"bin", media_type="image/png"),
                AudioUrl(url="http://audio"),
                VideoUrl(url="http://video"),
                DocumentUrl(url="http://doc"),
            ]
        )
    ]
    req = ModelRequest(parts=parts)
    text = message_to_text(req)
    assert "[Image URL: http://img]" in text
    assert "[Binary Content: image/png]" in text
    assert "[Audio URL: http://audio]" in text
    assert "[Video URL: http://video]" in text
    assert "[Document URL: http://doc]" in text


def test_a_user_line_carries_the_time_the_message_was_stamped():
    """A summary has to say when a question was asked; only the message knows."""
    from datetime import datetime, timezone

    stamped = ModelRequest(
        parts=[UserPromptPart(content="make it green")],
        timestamp=datetime(2026, 12, 11, 1, 20, tzinfo=timezone.utc),
    )
    shown = (
        datetime(2026, 12, 11, 1, 20, tzinfo=timezone.utc)
        .astimezone()
        .strftime("%Y-%m-%d %H:%M")
    )
    assert f"User [{shown}]: make it green" in message_to_text(stamped)
    # Built by hand: no time, and no invented one.
    plain = ModelRequest(parts=[UserPromptPart(content="hi")])
    assert message_to_text(plain) == "User: hi"


@pytest.mark.asyncio
async def test_consolidate_summaries_public():
    "Test consolidate_summaries public function."
    from zrb.llm.engine.summarizer.chunk_processor import consolidate_summaries

    agent = MagicMock()
    mock_result = MagicMock()
    mock_result.output = "<state_snapshot>Consolidated</state_snapshot>"
    agent.run = AsyncMock(return_value=mock_result)

    result = await consolidate_summaries("Summary text", agent, 100, True)
    assert "Consolidated" in result
    assert agent.run.called


@pytest.mark.asyncio
async def test_summarize_text_with_snapshot():
    "Test summarize_text handles state_snapshot tags correctly."
    from zrb.llm.engine.summarizer.text_summarizer import summarize_text_plain

    agent = MagicMock()
    mock_result = MagicMock()
    mock_result.output = (
        "Random text <state_snapshot>Important data</state_snapshot> more text"
    )
    agent.run = AsyncMock(return_value=mock_result)

    result = await summarize_text_plain("history", agent, MockLimiter(), 1000)
    assert "<state_snapshot>Important data</state_snapshot>" in result


@pytest.mark.asyncio
async def test_last_user_intent_instruction_injection():
    class MockInstructionLimiter:
        def count_tokens(self, content):
            if hasattr(content, "parts"):
                return 1000
            if isinstance(content, list):
                return 3000
            return len(str(content))

        def truncate_text(self, text, limit):
            return text[:limit]

    limiter = MockInstructionLimiter()
    agent = MagicMock()
    agent.last_prompt = None

    mock_run = AsyncMock()

    async def side_effect(prompt):
        result = MagicMock()
        result.output = "Summary"
        agent.last_prompt = prompt
        return result

    mock_run.side_effect = side_effect
    agent.run = mock_run

    messages = [
        ModelRequest(parts=[UserPromptPart(content="User message 1")]),
        ModelResponse(parts=[TextPart(content="AI message 1")]),
        ModelRequest(parts=[UserPromptPart(content="User message 2 - IMPORTANT")]),
    ]

    with patch("zrb.llm.contracts.config.limiter.is_turn_start", return_value=False):
        with patch(
            "zrb.llm.engine.summarizer.history_summarizer.history_assembly.validate_tool_pair_integrity",
            return_value=(True, []),
        ):
            await summarize_history(
                messages,
                agent=agent,
                limiter=limiter,
                summary_window=0,
                conversational_token_threshold=500,
            )

    found_instruction = False
    for call in agent.run.call_args_list:
        args, _ = call
        if args and isinstance(args[0], str):
            prompt = args[0]
            # The instruction names the last part's request and where it goes:
            # `<next>` is where an owed request lives, not `<overall_goal>` or
            # `<task_state>`, two sections the schema does not have.
            if (
                "This part ends the history" in prompt
                and "latest request" in prompt
                and "<next>" in prompt
            ):
                found_instruction = True
                break

    assert found_instruction, "Instruction not found in any agent call"
