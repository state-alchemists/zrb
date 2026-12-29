"""The opening turn a compaction re-appends is the session's first prompt alone.

After a compaction, message 0 is the compaction's own turn: the summary, the
historical marker, the opening, the re-attached skills and the rendered tail,
merged into one request by `ensure_alternating_roles`, with the prompts the user
typed next merged in behind them. Behaviour, not helpers: every test drives
`summarize_history` through several compactions and reads the history it returns.
"""

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pydantic_ai.messages import (
    BinaryContent,
    ModelRequest,
    ModelResponse,
    TextPart,
    UserPromptPart,
)

from zrb.llm.contracts.config.limiter import LLMLimiter
from zrb.llm.contracts.shared.message import ensure_alternating_roles
from zrb.llm.contracts.util.synthetic_part import (
    OPENING_MARKER,
    is_opening_marker_part,
    is_reattach_part,
    is_synthetic_user_part,
)
from zrb.llm.engine.summarizer import message_to_text
from zrb.llm.engine.summarizer.history_summarizer import summarize_history
from zrb.llm.engine.summarizer.history_summarizer.history_assembly import (
    assemble_summarized_history,
)

OPENING = "refactor the parser and fix the failing test"
SKILL_BLOCK = (
    '<ACTIVATED_SKILL name="core-coding">\nSkill activated. Follow it.\n'
    "</ACTIVATED_SKILL>"
)
PADDING = "recalled claim " * 100
IMAGE = BinaryContent(data=b"\x89PNG" + b"x" * 5000, media_type="image/png")


class CharLimiter(LLMLimiter):
    def count_tokens(self, content) -> int:
        if isinstance(content, str):
            return len(content) // 4
        if hasattr(content, "parts"):
            return 10
        return 0

    def truncate_text(self, text: str, max_tokens: int) -> str:
        return text[: max_tokens * 4]


@pytest.fixture(autouse=True)
def _quiet_dependencies():
    """The journal index and the skill registry have their own tests."""
    with (
        patch(
            "zrb.llm.engine.summarizer.history_summarizer.summary_fitting."
            "render_carried_context",
            return_value="",
        ),
        patch(
            "zrb.llm.capabilities.skill.manager.has_skill",
            return_value=True,
        ),
    ):
        yield


def _agent():
    agent = MagicMock()
    agent.run = AsyncMock(
        side_effect=lambda *a, **k: MagicMock(
            output=(
                "<state_snapshot>\n<where_we_are>w</where_we_are>\n<now>n</now>\n"
                "<next>1. x</next>\n<open_questions>(none)</open_questions>\n"
                "<done>d</done>\n<decisions>d</decisions>\n"
                "<landmines>l</landmines>\n<constraints>c</constraints>\n"
                "<files>f</files>\n<active_skills>none</active_skills>\n"
                "</state_snapshot>"
            )
        )
    )
    agent.system_prompt_parts = AsyncMock(return_value=[])
    return agent


async def _compress(history: list) -> list:
    return await summarize_history(
        history,
        agent=_agent(),
        summary_window=2,
        limiter=CharLimiter(),
        conversational_token_threshold=8000,
    )


def _turn(label: str, *, with_image: bool = False, skill: bool = False) -> list:
    """A user turn as the engine stores it: one prompt part per turn, holding the
    recall block, the user's words and the live context."""
    text = f"Stored claims for {label}\n{label}\n{PADDING}\n<live-context>{label}</live-context>"
    if skill:
        text += f"\n{SKILL_BLOCK}"
    content = [text, IMAGE] if with_image else text
    return [
        ModelRequest(parts=[UserPromptPart(content=content)]),
        ModelResponse(parts=[TextPart(content=f"answer to {label}")]),
    ]


def _user_prompts(message) -> list:
    return [p for p in message.parts if isinstance(p, UserPromptPart)]


def _genuine_user_prompts(message) -> list:
    return [
        p
        for p in _user_prompts(message)
        if not is_synthetic_user_part(p, message) and not is_reattach_part(p, message)
    ]


async def _compactions(
    count: int, opening: str = OPENING, **turn_options
) -> list[list]:
    """The history after each of *count* successive compactions, each followed
    by new turns the way a session continues: the first new prompt arrives with
    no model reply since the summary, so alternation merges it into message 0."""
    history = [
        ModelRequest(parts=[UserPromptPart(content=opening)]),
        ModelResponse(parts=[TextPart(content="on it")]),
        *_turn("t0", **turn_options),
    ]
    snapshots = []
    for index in range(count):
        history = await _compress(history)
        snapshots.append(history)
        history = ensure_alternating_roles(
            [*history, *_turn(f"t{index + 1}", **turn_options), *_turn(f"u{index}")]
        )
    return snapshots


@pytest.mark.asyncio
async def test_message_zero_holds_only_the_original_opening_after_three_compactions():
    snapshots = await _compactions(3)

    for history in snapshots:
        genuine = [
            p for p in _genuine_user_prompts(history[0]) if isinstance(p.content, str)
        ]
        assert [p.content for p in genuine] == [OPENING]


@pytest.mark.asyncio
async def test_each_compaction_labels_the_opening_as_history():
    snapshots = await _compactions(3)

    for history in snapshots:
        prompts = _user_prompts(history[0])
        texts = [str(p.content) for p in prompts]
        assert texts.count(OPENING_MARKER) == 1
        assert texts.index(OPENING_MARKER) < texts.index(OPENING)
        markers = [p for p in prompts if is_opening_marker_part(p, history[0])]
        assert len(markers) == 1
        assert [p.content for p in _genuine_user_prompts(history[0])] == [OPENING]


@pytest.mark.asyncio
async def test_the_compacted_turn_keeps_the_openings_own_time():
    old = datetime(2026, 12, 28, 10, 26, tzinfo=timezone.utc)
    history = [
        ModelRequest(
            parts=[UserPromptPart(content=OPENING, timestamp=old)], timestamp=old
        ),
        ModelResponse(parts=[TextPart(content="on it")]),
        *_turn("t0"),
        *_turn("t1"),
    ]

    compacted = await _compress(history)

    first = compacted[0]
    assert first.timestamp is not None
    shown = old.astimezone().strftime("%Y-%m-%d %H:%M")
    assert f"User [{shown}]: {OPENING}" in message_to_text(first)


@pytest.mark.asyncio
async def test_a_user_prompt_equal_to_the_marker_survives_compactions():
    snapshots = await _compactions(3, opening=OPENING_MARKER)

    for history in snapshots:
        prompts = _user_prompts(history[0])
        matching = [p for p in prompts if str(p.content) == OPENING_MARKER]
        assert len(matching) == 2
        assert is_opening_marker_part(matching[0], history[0])
        assert not is_opening_marker_part(matching[1], history[0])
        assert [p.content for p in _genuine_user_prompts(history[0])] == [
            OPENING_MARKER
        ]


@pytest.mark.asyncio
async def test_message_zero_does_not_grow_with_each_compaction():
    snapshots = await _compactions(4)

    sizes = [
        sum(len(str(getattr(p, "content", ""))) for p in history[0].parts)
        for history in snapshots
    ]

    # A carried prompt would add its whole padding (1.3k characters) per compaction.
    assert max(sizes) - min(sizes) < len(PADDING)


@pytest.mark.asyncio
async def test_an_attachment_in_a_merged_prompt_is_not_carried_forward():
    snapshots = await _compactions(3, with_image=True)

    for history in snapshots:
        for part in history[0].parts:
            assert isinstance(part.content, str)
            assert "PNG" not in part.content


@pytest.mark.asyncio
async def test_the_openings_own_attachment_becomes_a_one_line_placeholder():
    history = [
        ModelRequest(parts=[UserPromptPart(content=[OPENING, IMAGE])]),
        ModelResponse(parts=[TextPart(content="on it")]),
        *_turn("t0"),
        *_turn("t1"),
    ]

    compacted = await _compress(history)

    opening = _genuine_user_prompts(compacted[0])[0]
    assert isinstance(opening.content, str)
    assert OPENING in opening.content
    assert "[Binary Content: image/png]" in opening.content


@pytest.mark.asyncio
async def test_a_skill_in_a_dropped_merged_prompt_is_reattached():
    """The skill was carried inside a merged prompt that is no longer re-appended,
    so it is dropped like any other message's and eligible for re-attachment."""
    first = await _compactions(1)
    merged = ensure_alternating_roles(
        [*first[0], *_turn("t1", skill=True), *_turn("u1"), *_turn("u2")]
    )

    history = await _compress(merged)

    text = "\n".join(str(getattr(p, "content", "")) for p in history[0].parts)
    assert text.count("<ACTIVATED_SKILL") == 1
    assert "# Skills re-attached after compaction" in text


def test_an_opening_already_in_the_kept_tail_is_not_appended_twice():
    opening = ModelRequest(parts=[UserPromptPart(content=OPENING)])
    messages = [opening, ModelResponse(parts=[TextPart(content="on it")])]

    history = assemble_summarized_history(
        ModelRequest(parts=[UserPromptPart(content="# summary")]),
        messages,
        to_keep=[opening],
        verbatim_tail_message=None,
        structured_tail=[],
        limiter=CharLimiter(),
    )

    assert [p.content for p in _user_prompts(history[0])] == ["# summary"]


@pytest.mark.asyncio
async def test_a_first_prompt_that_starts_with_the_reattach_heading_stays_the_opening():
    """The heading alone is not compaction's: a user may open a session with it."""
    pasted = "# Skills re-attached after compaction\n\nwhy was this section dropped?"
    history = [
        ModelRequest(parts=[UserPromptPart(content=pasted)]),
        ModelResponse(parts=[TextPart(content="on it")]),
        *_turn("t0"),
        *_turn("t1"),
    ]

    snapshots = []
    for index in range(3):
        history = await _compress(history)
        snapshots.append(history)
        history = ensure_alternating_roles(
            [*history, *_turn(f"t{index + 2}"), *_turn(f"u{index}")]
        )

    for compacted in snapshots:
        texts = [str(p.content) for p in _user_prompts(compacted[0])]
        assert pasted in texts


@pytest.mark.asyncio
async def test_the_skill_turn_a_compaction_wrote_is_not_carried_as_the_opening():
    snapshots = await _compactions(3, skill=True)

    for history in snapshots:
        genuine = [str(p.content) for p in _genuine_user_prompts(history[0])]
        assert genuine == [OPENING]


@pytest.mark.asyncio
async def test_a_first_prompt_that_pastes_a_whole_summary_stays_the_opening():
    """The summary's heading and end marker are text a user can paste too, and a
    history this version wrote never reads parts by their text."""
    pasted = (
        "# SYSTEM: Automated Context Restoration\nmy notes\n"
        "<!-- end of automated summary -->"
    )
    history = [
        ModelRequest(parts=[UserPromptPart(content=pasted)]),
        ModelResponse(parts=[TextPart(content="on it")]),
        *_turn("t0"),
        *_turn("t1"),
    ]

    snapshots = []
    for index in range(3):
        history = await _compress(history)
        snapshots.append(history)
        history = ensure_alternating_roles(
            [*history, *_turn(f"t{index + 2}"), *_turn(f"u{index}")]
        )

    for compacted in snapshots:
        texts = [str(p.content) for p in _user_prompts(compacted[0])]
        assert texts.count(pasted) == 1
        # Beside it, and only once, the compaction's own summary.
        assert sum(t.startswith("# SYSTEM") for t in texts) == 2
