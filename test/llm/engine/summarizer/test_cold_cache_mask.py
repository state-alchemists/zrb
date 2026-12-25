"""Old tool results are masked when the quiet before a turn outlasted the cache.

`mask_cold_tool_results` is driven directly for the rules, and through the
history processor for the one place it hooks in.
"""

import os
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytest
from pydantic_ai.messages import (
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)

from zrb.llm.contracts.config.limiter import LLMLimiter
from zrb.llm.engine.agent.run.round_budget import MASK_AGE_MESSAGES
from zrb.llm.engine.summarizer.cold_cache_mask import (
    mask_cold_tool_results,
    seconds_since_last_response,
)
from zrb.llm.engine.summarizer.history_summarizer.summary_processor import (
    create_summarizer_history_processor,
)
from zrb.llm.engine.summarizer.message_processor import is_condensed_result
from zrb.llm.engine.summarizer.tool_result_pruner import (
    is_pruned_tool_result,
    spilled_path_of,
)

_MINUTES_ENV = "ZRB_LLM_COLD_CACHE_MASK_MINUTES"
_BODY = "line of tool output\n" * 100


class CharLimiter(LLMLimiter):
    """One token per character, so sizes are exact."""

    def count_tokens(self, content) -> int:
        if isinstance(content, list):
            return sum(len(str(m)) for m in content)
        return len(str(content))

    def truncate_text(self, text: str, max_tokens: int) -> str:
        return text[:max_tokens]


def _rounds(count: int, *, ago: timedelta, body: str = _BODY):
    """`count` tool rounds: a prompt, a call, a result, an answer (4 messages each)."""
    stamp = datetime.now(timezone.utc) - ago
    messages = []
    for i in range(count):
        messages += [
            ModelRequest(parts=[UserPromptPart(content=f"question {i}")]),
            ModelResponse(
                parts=[ToolCallPart("read_file", {"path": f"{i}"}, f"call-{i}")],
                timestamp=stamp,
            ),
            ModelRequest(
                parts=[ToolReturnPart("read_file", f"{body}{i}", f"call-{i}")]
            ),
            ModelResponse(parts=[TextPart(content=f"answer {i}")], timestamp=stamp),
        ]
    return messages


def _returns(messages):
    return [
        part
        for message in messages
        if isinstance(message, ModelRequest)
        for part in message.parts
        if isinstance(part, ToolReturnPart)
    ]


def _mask(messages, tmp_path, gap_minutes: float, monkeypatch, setting="20"):
    monkeypatch.setenv(_MINUTES_ENV, setting)
    return mask_cold_tool_results(
        messages,
        CharLimiter(),
        gap_seconds=gap_minutes * 60,
        session_name="chat",
        history_dir=str(tmp_path),
    )


def test_a_gap_below_the_threshold_returns_the_history_itself(tmp_path, monkeypatch):
    messages = _rounds(10, ago=timedelta(minutes=5))

    outcome = _mask(messages, tmp_path, 19, monkeypatch)

    assert outcome.messages is messages
    assert outcome.masked_results == 0
    assert not os.path.exists(tmp_path / "verbatim")


def test_a_gap_above_the_threshold_masks_only_results_older_than_the_window(
    tmp_path, monkeypatch
):
    messages = _rounds(10, ago=timedelta(minutes=30))

    outcome = _mask(messages, tmp_path, 30, monkeypatch)

    returns = _returns(outcome.messages)
    originals = _returns(messages)
    cutoff = len(messages) - MASK_AGE_MESSAGES
    for index, message in enumerate(outcome.messages):
        if index >= cutoff:
            assert message is messages[index]  # the recent window is untouched
    masked = [r for r in returns if is_pruned_tool_result(str(r.content))]
    # Each round is four messages and its result is the third; 40 - 20 = 20
    # messages are old, which holds the results of rounds 0-4.
    assert len(masked) == 5 == outcome.masked_results
    assert [r.content for r in returns[5:]] == [r.content for r in originals[5:]]
    assert outcome.masked_tokens > 0


def test_a_masked_result_points_at_its_verbatim_file(tmp_path, monkeypatch):
    messages = _rounds(10, ago=timedelta(minutes=30))

    outcome = _mask(messages, tmp_path, 30, monkeypatch)

    first = _returns(outcome.messages)[0]
    path = spilled_path_of(first.content)
    assert path is not None and path.startswith(str(tmp_path))
    assert open(path, encoding="utf-8").read() == f"{_BODY}0"
    assert is_condensed_result(first.content, "call-0", "chat", str(tmp_path))


def test_pairing_is_kept(tmp_path, monkeypatch):
    messages = _rounds(10, ago=timedelta(minutes=30))

    outcome = _mask(messages, tmp_path, 30, monkeypatch)

    assert len(outcome.messages) == len(messages)
    assert [type(m) for m in outcome.messages] == [type(m) for m in messages]
    assert [(r.tool_call_id, r.tool_name) for r in _returns(outcome.messages)] == [
        (r.tool_call_id, r.tool_name) for r in _returns(messages)
    ]


def test_it_is_idempotent(tmp_path, monkeypatch):
    messages = _rounds(10, ago=timedelta(minutes=30))
    first = _mask(messages, tmp_path, 30, monkeypatch)

    second = _mask(first.messages, tmp_path, 30, monkeypatch)

    assert second.masked_results == 0
    assert second.messages is first.messages


def test_the_setting_at_zero_turns_it_off(tmp_path, monkeypatch):
    messages = _rounds(10, ago=timedelta(days=2))

    outcome = _mask(messages, tmp_path, 60 * 48, monkeypatch, setting="0")

    assert outcome.messages is messages


def test_small_results_are_kept(tmp_path, monkeypatch):
    messages = _rounds(10, ago=timedelta(minutes=30), body="ok ")

    outcome = _mask(messages, tmp_path, 30, monkeypatch)

    assert outcome.messages is messages


def test_a_result_that_cannot_be_saved_is_kept(tmp_path, monkeypatch):
    messages = _rounds(10, ago=timedelta(minutes=30))
    monkeypatch.setenv(_MINUTES_ENV, "20")

    outcome = mask_cold_tool_results(
        messages,
        CharLimiter(),
        gap_seconds=1800,
        spill=lambda *args, **kwargs: None,
    )

    assert outcome.messages is messages


def test_a_history_that_ends_on_pending_calls_is_left_alone(tmp_path, monkeypatch):
    messages = _rounds(10, ago=timedelta(minutes=30))
    messages.append(
        ModelResponse(parts=[ToolCallPart("read_file", {"path": "x"}, "pending")])
    )

    outcome = _mask(messages, tmp_path, 30, monkeypatch)

    assert outcome.messages is messages


def test_the_gap_is_read_from_the_newest_response():
    now = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)
    messages = _rounds(2, ago=timedelta(0))
    messages[-1] = ModelResponse(
        parts=[TextPart(content="done")], timestamp=now - timedelta(minutes=25)
    )

    assert seconds_since_last_response(messages, now) == 25 * 60
    assert seconds_since_last_response([messages[0]], now) is None


@pytest.mark.asyncio
async def test_the_processor_masks_a_cold_history_and_spares_a_warm_one(
    tmp_path, monkeypatch
):
    monkeypatch.setenv(_MINUTES_ENV, "20")
    monkeypatch.setenv(
        "ZRB_LLM_CONVERSATIONAL_SUMMARIZATION_TOKEN_THRESHOLD", "1000000"
    )
    monkeypatch.setenv("ZRB_LLM_MESSAGE_SUMMARIZATION_TOKEN_THRESHOLD", "100000")
    process = create_summarizer_history_processor(
        conversational_agent=MagicMock(),
        limiter=CharLimiter(),
        session_name="chat",
        history_dir=str(tmp_path),
    )
    warm = _rounds(10, ago=timedelta(minutes=5))
    cold = _rounds(10, ago=timedelta(minutes=45))

    warm_out = await process(warm)
    cold_out = await process(cold)

    assert not any(is_pruned_tool_result(str(r.content)) for r in _returns(warm_out))
    assert sum(is_pruned_tool_result(str(r.content)) for r in _returns(cold_out)) == 5
