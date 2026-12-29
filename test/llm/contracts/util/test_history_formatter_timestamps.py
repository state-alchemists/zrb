"Each prompt in a merged history message keeps the time it was written."

from datetime import datetime, timezone

from pydantic_ai.messages import ModelRequest, UserPromptPart

from zrb.llm.contracts.util.history_formatter import format_history_as_text


def test_each_user_part_keeps_its_own_time():
    "A merged request shows each prompt with the time that prompt was written."
    old = datetime(2026, 12, 28, 10, 26, tzinfo=timezone.utc)
    new = datetime(2026, 12, 29, 1, 1, tzinfo=timezone.utc)
    messages = [
        ModelRequest(
            parts=[
                UserPromptPart(content="old request", timestamp=old),
                UserPromptPart(content="new request", timestamp=new),
            ],
            timestamp=new,
        )
    ]

    result = format_history_as_text(messages)

    old_shown = old.strftime("%H:%M")
    new_shown = new.strftime("%H:%M")
    assert f"💬 {old_shown} >> old request" in result
    assert f"💬 {new_shown} >> new request" in result


def test_a_prompt_without_its_own_time_uses_the_message_time():
    when = datetime(2026, 12, 11, 1, 20, tzinfo=timezone.utc)
    messages = [
        ModelRequest(
            parts=[UserPromptPart(content="make it green", timestamp=None)],
            timestamp=when,
        )
    ]

    result = format_history_as_text(messages)

    assert f"💬 {when.strftime('%H:%M')} >> make it green" in result
