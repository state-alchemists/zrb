"""The one retry a malformed snapshot gets, and what bounds it.

Compaction replaces the history with a `<state_snapshot>` block. When the model
answers with prose instead, zrb asks once more: one call, carrying the reply
whole, measured against the window of the model that will answer. Every test
drives `summarize_history` with fakes that answer badly and asserts on what the
agent was actually sent.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pydantic_ai.messages import (
    ModelRequest,
    ModelResponse,
    TextPart,
    UserPromptPart,
)

from zrb.llm.contracts.config.limiter import LLMLimiter
from zrb.llm.engine.summarizer import summarize_history

JOURNAL_PATCH = "zrb.llm.engine.summarizer.history_summarizer.summary_fitting.render_carried_context"
CHARS_PER_TOKEN = 4


class CharLimiter(LLMLimiter):
    """Four characters per token, so a cap in tokens reads as a size in text."""

    def count_tokens(self, content) -> int:
        if isinstance(content, str):
            return len(content) // CHARS_PER_TOKEN
        if hasattr(content, "parts"):
            return 10
        if isinstance(content, list):
            return len(content) * 10
        return 0

    def truncate_text(self, text: str, max_tokens: int) -> str:
        return text[: max_tokens * CHARS_PER_TOKEN]


async def _unchanged(summary_text, *_args, **_kwargs) -> str:
    return summary_text


@pytest.fixture(autouse=True)
def _quiet_dependencies():
    """Consolidation and the journal index have their own tests.

    Consolidation would spend the fake outputs here, and a real journal index
    would eat the cap these tests are about.
    """
    with (
        patch(
            "zrb.llm.engine.summarizer.history_summarizer.summary_fitting.consolidate_summaries",
            new=AsyncMock(side_effect=_unchanged),
        ),
        patch(JOURNAL_PATCH, return_value=""),
    ):
        yield


def _snapshot(tag: str = "", padding: str = "") -> str:
    """A summary shaped the way `conversational_summarizer.md` asks for."""
    return (
        "<state_snapshot>\n"
        f"<where_we_are>branch fix/{tag}</where_we_are>\n"
        f"<now>ship {tag}</now>\n"
        "<next>1. [READY] run the split tests</next>\n"
        "<open_questions>(none)</open_questions>\n"
        f"<done>PR #{tag} merged</done>\n"
        "<decisions>the split is token-first, ADR-0041</decisions>\n"
        "<landmines>the changelog has two footers</landmines>\n"
        "<constraints>never merge without a word</constraints>\n"
        "<files>history_splitter.py: the split</files>\n"
        "<active_skills>core-coding</active_skills>\n"
        "</state_snapshot>"
        f"{padding}"
    )


def _history() -> list:
    return [
        ModelRequest(parts=[UserPromptPart(content="User 1")]),
        ModelResponse(parts=[TextPart(content="AI 1")]),
        ModelRequest(parts=[UserPromptPart(content="User 2")]),
        ModelResponse(parts=[TextPart(content="AI 2")]),
    ]


def _agent(*outputs: str):
    agent = MagicMock()
    agent.run = AsyncMock(side_effect=[MagicMock(output=out) for out in outputs])
    # The retry reserves what the agent's own instructions cost; these fakes
    # carry none.
    agent.system_prompt_parts = AsyncMock(return_value=[])
    return agent


async def _compress(agent, history, limiter=None, **kwargs) -> list:
    # Threshold 8000 tokens, so the summarizer never chunks these fakes and the
    # message window is what decides the split: the newest turn stays verbatim.
    return await summarize_history(
        history,
        agent=agent,
        summary_window=2,
        limiter=limiter or CharLimiter(),
        conversational_token_threshold=8000,
        **kwargs,
    )


def _summary_text(history: list) -> str:
    """Every part of the summary turn: the block, then the user's own words."""
    return "\n".join(str(getattr(part, "content", "")) for part in history[0].parts)


@pytest.mark.asyncio
async def test_the_snapshot_retry_is_one_call_even_when_the_reply_is_long():
    """A rewrite that is chunked has its instruction summarised with the text.

    The retry prompt opens with "rewrite this as exactly one <state_snapshot>".
    Sent through the chunking entry point, a reply long enough to be split has
    that instruction cut away with the first piece, each piece is summarised as
    a document, and the pieces are consolidated — three or four calls that cannot
    produce the block, where the retry exists to be one answer.
    """
    long_prose = "Summary content\n" + "y" * 40_000
    agent = _agent(
        long_prose, _snapshot("it"), "chunk one", "chunk two", "consolidated"
    )

    history = await _compress(agent, _history())

    # The summary, then the rewrite — no chunking, no consolidation under it.
    assert agent.run.await_count == 2
    assert "ship it" in _summary_text(history)


@pytest.mark.asyncio
async def test_the_snapshot_retry_sends_the_reply_whole():
    """The snapshot is written from the whole reply or not at all.

    Clipping the reply to the room an instruction leaves drops whatever sat in
    the middle, and a decision halfway down a summary is exactly the fact the
    next agent needs. The rewrite that comes back is then accepted as the
    handoff while missing it, which is worse than no retry.
    """
    middle = "DECISION: keep the migration on hold\n"
    long_prose = "Summary content\n" + "y" * 20_000 + middle + "y" * 20_000
    agent = _agent(long_prose, _snapshot("it"), "spare")

    await _compress(agent, _history())

    sent = agent.run.call_args_list[1].args[0]
    assert middle in sent
    assert "Rewrite it as exactly one <state_snapshot>" in sent


class ModelAwareLimiter(CharLimiter):
    """A window that depends on which model will answer the request."""

    def get_effective_context_window(self, model=None) -> int:
        name = getattr(model, "model_name", None)
        name = name if isinstance(name, str) else str(model)
        return 8100 if "tiny" in name else 200_000


@pytest.mark.asyncio
async def test_the_retry_measures_the_window_of_the_model_that_answers():
    """The conversation's model is not the summariser's when a small one is set.

    A window read from the chat's model lets through a request the small
    summariser cannot take, and the rejection lands in the same `gather` that
    keeps the malformed reply — the retry failing in the case it was added for.
    """
    agent = _agent("Summary content only", _snapshot("it"))
    agent.model = "ollama:tiny-summarizer"

    history = await _compress(agent, _history(), limiter=ModelAwareLimiter())

    assert agent.run.await_count == 1  # the summary; the retry does not fit
    assert "Summary content only" in _summary_text(history)


class TightWindowLimiter(CharLimiter):
    """A request budget smaller than the retry's instruction alone."""

    def get_effective_context_window(self, model=None) -> int:
        return 100


class PromptHeavyLimiter(CharLimiter):
    """A window that fits the answer and the reply, but not the instructions too."""

    def get_effective_context_window(self, model=None) -> int:
        return 9000


@pytest.mark.asyncio
async def test_the_retry_counts_the_prompt_the_summariser_carries():
    """The window holds the system prompt as well as the instruction and reply.

    A budget of window minus answer alone lets a request through that overruns
    once the agent's own instructions are added — the provider refuses it, and
    the refusal lands in the `gather` that keeps the malformed reply. The runner
    reserves the same quantity before it fits a history.
    """
    agent = _agent("Summary content only", _snapshot("it"))
    agent.system_prompt_parts = AsyncMock(
        return_value=[SimpleNamespace(content="s" * 4000)]  # 1000 tokens
    )

    history = await _compress(agent, _history(), limiter=PromptHeavyLimiter())

    assert agent.run.await_count == 1  # no room left for the retry
    assert "Summary content only" in _summary_text(history)


@pytest.mark.asyncio
async def test_the_snapshot_retry_is_skipped_when_the_request_cannot_fit():
    """One call that fits, or none: a request the provider refuses is no retry.

    The budget measured is the model's window, not the summary threshold, so the
    retry is dropped only when the instruction plus the whole reply overruns what
    the model can be sent. The reply already in hand is kept, which is what a
    compaction without a retry would have left.
    """
    agent = _agent("Summary content only", _snapshot("it"))

    history = await _compress(agent, _history(), limiter=TightWindowLimiter())

    assert agent.run.await_count == 1  # the summary; the retry is skipped
    assert "Summary content only" in _summary_text(history)
