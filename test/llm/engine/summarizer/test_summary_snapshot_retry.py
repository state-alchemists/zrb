"""The second ask: what a compaction does when its reply is not a snapshot.

A model handed a long history sometimes answers the conversation instead of
summarizing it. The summarizer asks once more, naming what is missing, and
keeps the reply it already has when the second ask fails or comes back wrong.

The helpers here mirror `test_summary_handoff.py`; they are repeated rather than
shared because the two files must stand alone — a test module that imports
another one's fixtures silently stops applying its own setup.
"""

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
    """Consolidation and the journal index have their own tests: a real one
    would spend the fake outputs these tests count."""
    with (
        patch(
            "zrb.llm.engine.summarizer.history_summarizer.summary_fitting.consolidate_summaries",
            new=AsyncMock(side_effect=_unchanged),
        ),
        patch(JOURNAL_PATCH, return_value=""),
    ):
        yield


def _snapshot(tag: str = "") -> str:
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
    return agent


async def _compress(agent, history, **kwargs) -> list:
    # Threshold 8000 tokens, so the summarizer never chunks these fakes and the
    # message window is what decides the split: the newest turn stays verbatim.
    return await summarize_history(
        history,
        agent=agent,
        summary_window=2,
        limiter=CharLimiter(),
        conversational_token_threshold=8000,
        **kwargs,
    )


def _summary_text(history: list) -> str:
    """Every part of the summary turn: the block, then the user's own words."""
    return "\n".join(str(getattr(part, "content", "")) for part in history[0].parts)


def _block(history: list) -> str:
    """Only what zrb inserted: framing, snapshot, journal index, archive note."""
    return str(getattr(history[0].parts[0], "content", ""))


@pytest.mark.asyncio
async def test_a_reply_that_is_not_a_snapshot_is_asked_for_once_more():
    """A model can answer the conversation instead of summarizing it. One ask
    turns that into the snapshot the next turn is promised."""
    agent = _agent(
        "Both months are read. Your commitments are five million.", _snapshot("7")
    )

    history = await _compress(agent, _history())

    assert agent.run.await_count == 2
    assert "it holds no <state_snapshot> block" in agent.run.await_args_list[1].args[0]
    assert "<state_snapshot>" in _summary_text(history)
    assert "Both months are read" not in _summary_text(history)


@pytest.mark.asyncio
async def test_the_second_ask_names_the_sections_that_were_missing():
    """Naming what is missing is cheaper than restating the schema, and it is the
    one fault the model cannot read off its own reply."""
    short = _snapshot("7").replace("<next>1. [READY] run the split tests</next>\n", "")
    agent = _agent(short, _snapshot("7"))

    await _compress(agent, _history())

    retry_prompt = agent.run.await_args_list[1].args[0]
    assert "it is missing <next>" in retry_prompt


@pytest.mark.asyncio
async def test_a_second_malformed_reply_keeps_the_first():
    """One ask, not a loop: a model that could not answer in the shape with the
    whole history in front of it is not asked a third time."""
    agent = _agent("first junk", "second junk")

    history = await _compress(agent, _history())

    assert agent.run.await_count == 2
    assert "first junk" in _summary_text(history)


@pytest.mark.asyncio
async def test_a_failed_second_ask_keeps_the_reply_in_hand():
    """The retry is an improvement, not a repair: losing a compaction to a second
    ask would make the guard worse than the fault it guards. A raising call is
    collected rather than raised, so the summary the first answer paid for is
    still written."""
    agent = MagicMock()
    agent.run = AsyncMock(
        side_effect=[MagicMock(output="first junk"), RuntimeError("provider down")]
    )

    history = await _compress(agent, _history())

    assert agent.run.await_count == 2
    assert "first junk" in _summary_text(history)


@pytest.mark.asyncio
async def test_a_well_formed_snapshot_costs_one_call():
    agent = _agent(_snapshot("7"))

    history = await _compress(agent, _history())

    assert agent.run.await_count == 1
    assert "<state_snapshot>" in _summary_text(history)


@pytest.mark.asyncio
async def test_a_compaction_with_nothing_to_archive_points_nowhere():
    """Every summarized message was a prior summary, which the archive does not
    repeat: there is no file to point at, and no failure to report."""
    prior = [
        ModelRequest(
            parts=[
                UserPromptPart(content="# SYSTEM: Automated Context Restoration\nold")
            ]
        )
        for _ in range(3)
    ]

    with patch(
        "zrb.llm.engine.summarizer.history_summarizer.summary_flow.zrb_print"
    ) as printed:
        history = await _compress(_agent("Summary content"), [*prior, *_history()[2:]])

    assert "Summary content" in _summary_text(history)  # still compacted
    assert "## Verbatim history archive" not in _block(history)
    warnings = [str(call.args[0]) for call in printed.call_args_list]
    assert not any("could not be written" in warning for warning in warnings)
