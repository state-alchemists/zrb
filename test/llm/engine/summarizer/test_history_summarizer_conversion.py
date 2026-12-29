from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic_ai.messages import ModelRequest, UserPromptPart

from zrb.llm.engine.summarizer import message_to_text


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


def test_a_user_line_carries_the_time_its_part_was_stamped():
    """A summary has to say when a question was asked; the part knows."""
    from datetime import datetime, timezone

    when = datetime(2026, 12, 11, 1, 20, tzinfo=timezone.utc)
    stamped = ModelRequest(
        parts=[UserPromptPart(content="make it green", timestamp=when)],
        timestamp=when,
    )
    shown = when.astimezone().strftime("%Y-%m-%d %H:%M")
    assert f"User [{shown}]: make it green" in message_to_text(stamped)
    # Built by hand with no message time: no invented time, whatever the part
    # defaulted to.
    plain = ModelRequest(parts=[UserPromptPart(content="hi")])
    assert message_to_text(plain) == "User: hi"


def test_an_unstamped_message_reads_without_a_time():
    from datetime import datetime, timezone

    when = datetime(2026, 12, 11, 1, 20, tzinfo=timezone.utc)
    stamped = ModelRequest(
        parts=[UserPromptPart(content="make it green", timestamp=when)],
    )

    assert message_to_text(stamped) == "User: make it green"


def test_a_prompt_without_its_own_time_uses_the_message_time():
    from datetime import datetime, timezone

    when = datetime(2026, 12, 11, 1, 20, tzinfo=timezone.utc)
    stamped = ModelRequest(
        parts=[UserPromptPart(content="make it green", timestamp=None)],
        timestamp=when,
    )

    assert (
        f"User [{when.astimezone().strftime('%Y-%m-%d %H:%M')}]: make it green"
        in message_to_text(stamped)
    )


def test_a_merged_message_keeps_each_user_prompts_own_time():
    """Role alternation puts several prompts in one message; each keeps its time."""
    from datetime import datetime, timezone

    old = datetime(2026, 12, 28, 10, 26, tzinfo=timezone.utc)
    new = datetime(2026, 12, 29, 1, 1, tzinfo=timezone.utc)
    merged = ModelRequest(
        parts=[
            UserPromptPart(content="old request", timestamp=old),
            UserPromptPart(content="new request", timestamp=new),
        ],
        timestamp=new,
    )

    text = message_to_text(merged)

    old_shown = old.astimezone().strftime("%Y-%m-%d %H:%M")
    new_shown = new.astimezone().strftime("%Y-%m-%d %H:%M")
    assert f"User [{old_shown}]: old request" in text
    assert f"User [{new_shown}]: new request" in text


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
