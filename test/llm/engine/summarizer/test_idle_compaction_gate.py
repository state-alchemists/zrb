"""A quiet chat near its trigger is compacted; any other is left as it is.

`compact_idle_history` is the gate the idle job runs: these tests drive it
through the package it is exported from, and read what reached the summarizer.
That the summary forks the turn's request is pinned in `test_summary_fork.py`,
the file that runs the real fork.
"""

import pytest
from pydantic_ai.messages import ModelRequest, ModelResponse, TextPart, UserPromptPart

from zrb.config.config import CFG
from zrb.llm.contracts.config.limiter import LLMLimiter
from zrb.llm.contracts.shared.usage_log import COMPACTION_IDLE
from zrb.llm.engine.summarizer import compact_idle_history
from zrb.llm.engine.summarizer.history_summarizer import summary_processor

_THRESHOLD_ENV = "ZRB_LLM_CONVERSATIONAL_SUMMARIZATION_TOKEN_THRESHOLD"


class FixedLimiter(LLMLimiter):
    """Every message costs the same, so a gate is easy to predict."""

    def __init__(self, per_message: int = 10):
        super().__init__()
        self.per_message = per_message

    def count_tokens(self, content) -> int:
        if isinstance(content, list):
            return len(content) * self.per_message
        return self.per_message

    def truncate_text(self, text: str, max_tokens: int) -> str:
        return text


def _turns(count: int):
    """`count` question/answer pairs, two messages each."""
    messages = []
    for i in range(count):
        messages.append(ModelRequest(parts=[UserPromptPart(content=f"question {i}")]))
        messages.append(ModelResponse(parts=[TextPart(content=f"answer {i}")]))
    return messages


@pytest.fixture
def summarized(monkeypatch):
    """What reached `summarize_history`, which answers with a one-message history."""
    calls: list[dict] = []

    async def summarize(messages, **kwargs):
        calls.append({"messages": messages, **kwargs})
        return messages[-1:]

    monkeypatch.setattr(summary_processor, "summarize_history", summarize)
    monkeypatch.setenv(_THRESHOLD_ENV, "100")
    return calls


@pytest.mark.asyncio
async def test_a_history_below_the_gate_is_left_alone(summarized):
    history = _turns(3)  # 60 tokens; the gate is 70 of 100

    result = await compact_idle_history(
        history, limiter=FixedLimiter(), threshold_ratio=0.7
    )

    assert result is history
    assert summarized == []


@pytest.mark.asyncio
async def test_a_history_at_the_gate_is_compacted_and_says_why(summarized):
    history = _turns(4)  # 80 tokens against a gate of 70

    result = await compact_idle_history(
        history,
        limiter=FixedLimiter(),
        threshold_ratio=0.7,
        session_name="quiet-chat",
    )

    assert len(result) == 1
    (call,) = summarized
    assert call["messages"] is history, "the history goes as the turn sent it"
    assert call["conversational_token_threshold"] == 100
    assert call["session_name"] == "quiet-chat"
    detail = call["compaction"]
    assert detail.reason == COMPACTION_IDLE
    assert (detail.history_tokens, detail.allowed_tokens) == (80, 70)
    assert detail.messages == 8


@pytest.mark.asyncio
async def test_the_ratio_comes_from_its_setting(summarized, monkeypatch):
    monkeypatch.setattr(CFG, "LLM_IDLE_COMPACTION_THRESHOLD_RATIO", 0.9, raising=False)

    await compact_idle_history(_turns(4), limiter=FixedLimiter())

    assert summarized == [], "80 tokens is under a 90-token gate"


@pytest.mark.asyncio
async def test_a_ratio_of_zero_compacts_any_quiet_history(summarized):
    await compact_idle_history(_turns(1), limiter=FixedLimiter(), threshold_ratio=0)

    assert len(summarized) == 1


@pytest.mark.asyncio
async def test_a_ratio_past_one_is_the_trigger_itself(summarized):
    """A gate past the trigger would be one no history reaches between turns:
    the turn that crossed it compacts first. It is clamped to the trigger."""
    await compact_idle_history(_turns(5), limiter=FixedLimiter(), threshold_ratio=3)

    (call,) = summarized
    assert call["compaction"].allowed_tokens == 100


@pytest.mark.asyncio
async def test_an_empty_history_is_left_alone(summarized):
    assert (
        await compact_idle_history([], limiter=FixedLimiter(), threshold_ratio=0) == []
    )
    assert summarized == []
