from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pydantic_ai.messages import (
    AudioUrl,
    BinaryContent,
    CachePoint,
    DocumentUrl,
    ImageUrl,
    ModelMessage,
    ModelRequest,
    ModelResponse,
    SystemPromptPart,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
    VideoUrl,
)

from zrb.llm.engine.summarizer import (
    create_summarizer_history_processor,
    message_to_text,
    model_request_to_text,
    model_response_to_text,
    summarize_history,
    summarize_long_text,
    summarize_messages,
)
from zrb.llm.engine.summarizer.tool_result_pruner import PRUNED_PREFIX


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


@pytest.mark.asyncio
async def test_summarize_fat_tool_results():
    limiter = MockLimiter()
    agent = MagicMock()
    mock_result = MagicMock()
    mock_result.output = "Short summary"
    agent.run = AsyncMock(return_value=mock_result)

    fat_content = "A" * 1000
    msg = ModelRequest(
        parts=[ToolReturnPart(content=fat_content, tool_name="test", tool_call_id="1")]
    )

    new_messages = await summarize_messages(
        [msg],
        agent=agent,
        limiter=limiter,
        message_token_threshold=400,
    )

    assert len(new_messages) == 1
    summarized = new_messages[0].parts[0]
    assert isinstance(summarized, ToolReturnPart)
    assert isinstance(summarized.content, str)
    assert summarized.content.startswith(PRUNED_PREFIX)
    assert "Full output: `" in summarized.content
    # No model call: the output is replaced by a head, a tail, and a pointer.
    agent.run.assert_not_called()
    spill_path = summarized.content.split("`")[1]
    with open(spill_path, encoding="utf-8") as spill_file:
        assert spill_file.read() == fat_content


def test_message_to_text():
    req = ModelRequest(parts=[UserPromptPart(content="User input", timestamp=None)])
    res = ModelResponse(parts=[TextPart(content="Model output")])

    assert "User: User input" in message_to_text(req)
    assert "AI: Model output" in message_to_text(res)
    assert "None" in message_to_text(None)


def test_model_request_to_text_complex():
    parts = [
        SystemPromptPart(content="Sys prompt"),
        UserPromptPart(content="Hello", timestamp=None),
        ToolReturnPart(content="Result", tool_name="calc", tool_call_id="1"),
        UserPromptPart(
            timestamp=None,
            content=[
                "Multi-part",
                ImageUrl(url="http://img"),
                BinaryContent(data=b"bin", media_type="image/png"),
                AudioUrl(url="http://audio"),
                VideoUrl(url="http://video"),
                DocumentUrl(url="http://doc"),
                CachePoint(),
            ],
        ),
    ]
    req = ModelRequest(parts=parts)
    text = model_request_to_text(req)
    assert "System: Sys prompt" in text
    assert "User: Hello" in text
    assert "Tool Result (calc): Result" in text
    assert "User: Multi-part" in text
    assert "[Image URL: http://img]" in text
    assert "[Binary Content: image/png]" in text
    assert "[Audio URL: http://audio]" in text
    assert "[Video URL: http://video]" in text
    assert "[Document URL: http://doc]" in text
    assert "[Unknown User Content: CachePoint]" in text


def test_model_response_to_text_complex():
    parts = [
        TextPart(content="Thinking..."),
        ToolCallPart(tool_name="search", args={"q": "zrb"}, tool_call_id="2"),
        ToolReturnPart(
            content="Result in response", tool_name="extra", tool_call_id="3"
        ),
    ]
    res = ModelResponse(parts=parts)
    text = model_response_to_text(res)
    assert "AI: Thinking..." in text
    assert "AI Tool Call [2]: search({'q': 'zrb'})" in text
    assert "AI Tool Result (extra): Result in response" in text


@pytest.mark.asyncio
async def test_summarizer_early_exit():
    limiter = MockLimiter()
    messages: list[ModelMessage] = [ModelRequest(parts=[UserPromptPart(content="hi")])]

    result = await summarize_history(
        messages,
        limiter=limiter,
        summary_window=10,
        conversational_token_threshold=2000,
    )
    assert result == messages


@pytest.mark.asyncio
async def test_summarizer_does_not_skip_when_to_summarize_tokens_exceed_threshold():
    limiter = MockLimiter()
    content = "x" * 8
    messages: list[ModelMessage] = [
        ModelRequest(parts=[UserPromptPart(content=content)]),
        ModelRequest(parts=[UserPromptPart(content=content)]),
        ModelRequest(parts=[UserPromptPart(content=content)]),
        ModelRequest(parts=[UserPromptPart(content=content)]),
        ModelRequest(parts=[UserPromptPart(content=content)]),
    ]

    agent = MagicMock()
    agent_result = MagicMock()
    agent_result.output = "summary text"
    agent.run = AsyncMock(return_value=agent_result)

    result = await summarize_history(
        messages,
        agent=agent,
        limiter=limiter,
        summary_window=1,
        conversational_token_threshold=100,
    )

    assert result != messages
    assert agent.run.called


@pytest.mark.asyncio
async def test_create_summarizer_history_processor_flow():
    limiter = MockLimiter()
    msg_agent = MagicMock()
    conv_agent = MagicMock()

    msg_result = MagicMock()
    msg_result.output = "msg summary"
    msg_agent.run = AsyncMock(return_value=msg_result)

    conv_result = MagicMock()
    conv_result.output = "conv summary"
    conv_agent.run = AsyncMock(return_value=conv_result)

    processor = create_summarizer_history_processor(
        conversational_agent=conv_agent,
        message_agent=msg_agent,
        limiter=limiter,
        conversational_token_threshold=10,
        message_token_threshold=30,
        summary_window=0,
    )

    messages: list[ModelMessage] = [
        ModelRequest(
            parts=[
                ToolReturnPart(
                    content="Very long tool result content to trigger agent",
                    tool_name="t",
                    tool_call_id="1",
                )
            ]
        ),
        ModelRequest(parts=[UserPromptPart(content="turn start")]),
        ModelRequest(parts=[UserPromptPart(content="active turn")]),
    ]

    with patch(
        "zrb.llm.contracts.config.limiter.is_turn_start",
        side_effect=[False, True, False],
    ):
        new_history = await processor(messages)

    assert len(new_history) == 1
    assert "Automated Context Restoration" in message_to_text(new_history[0])

    assert "conv summa" in message_to_text(new_history[0])
    # The tool result is pruned deterministically; only the conversation summary
    # still calls a model.
    assert not msg_agent.run.called
    assert conv_agent.run.called


@pytest.mark.asyncio
async def test_summarize_long_text_chunking():
    limiter = MockLimiter()
    agent = MagicMock()

    mock_result = MagicMock()
    mock_result.output = "Chunk summary"
    agent.run = AsyncMock(return_value=mock_result)

    long_text = "A" * 500
    summary = await summarize_long_text(long_text, agent, limiter, 100)

    assert "Chunk summary" in summary
    assert agent.run.call_count > 1


@pytest.mark.asyncio
async def test_summarize_history_with_multiple_snapshots():
    limiter = MockLimiter()
    agent = MagicMock()

    mock_result = MagicMock()
    mock_result.output = "Consolidated summary <state_snapshot>...</state_snapshot>"
    agent.run = AsyncMock(return_value=mock_result)

    messages: list[ModelMessage] = [
        ModelRequest(parts=[UserPromptPart(content="a" * 50)]),
        ModelRequest(parts=[UserPromptPart(content="b" * 50)]),
        ModelRequest(parts=[UserPromptPart(content="c" * 50)]),
    ]

    with patch("zrb.llm.contracts.config.limiter.is_turn_start", return_value=True):
        with patch(
            "zrb.llm.engine.summarizer.history_summarizer.summary_fitting.write_forked_summary",
            return_value="<state_snapshot>1</state_snapshot> <state_snapshot>2</state_snapshot>",
        ):
            new_history = await summarize_history(
                messages,
                agent=agent,
                summary_window=0,
                limiter=limiter,
                conversational_token_threshold=100,
            )

    assert len(new_history) <= 3
    assert any("<state_snapshot>" in message_to_text(m) for m in new_history)


@pytest.mark.asyncio
async def test_summarize_history_bakes_journal_index_into_summary():
    "When a journal index exists, summarization re-seeds it into the summary."
    limiter = MockLimiter()
    agent = MagicMock()
    mock_result = MagicMock()
    mock_result.output = "summary text"
    agent.run = AsyncMock(return_value=mock_result)

    messages: list[ModelMessage] = [
        ModelRequest(parts=[UserPromptPart(content="a" * 50)]),
        ModelRequest(parts=[UserPromptPart(content="b" * 50)]),
    ]

    journal_block = "<journal-index>\nMy Hub\n</journal-index>"
    with (
        patch("zrb.llm.contracts.config.limiter.is_turn_start", return_value=True),
        patch(
            "zrb.llm.engine.summarizer.history_summarizer.summary_fitting.write_forked_summary",
            return_value="old conversation summary",
        ),
        patch(
            "zrb.llm.engine.summarizer.history_summarizer.summary_fitting.render_carried_context",
            return_value=journal_block,
        ),
    ):
        new_history = await summarize_history(
            messages, agent=agent, limiter=limiter, force=True
        )

    assert any("<journal-index>" in message_to_text(m) for m in new_history)
    assert any("My Hub" in message_to_text(m) for m in new_history)


@pytest.mark.asyncio
async def test_summarize_history_without_journal_index_is_unaffected():
    """No journal index → summary is produced without a journal block."""
    limiter = MockLimiter()
    agent = MagicMock()
    mock_result = MagicMock()
    mock_result.output = "summary text"
    agent.run = AsyncMock(return_value=mock_result)

    messages: list[ModelMessage] = [
        ModelRequest(parts=[UserPromptPart(content="a" * 50)])
    ]

    with (
        patch("zrb.llm.contracts.config.limiter.is_turn_start", return_value=True),
        patch(
            "zrb.llm.engine.summarizer.history_summarizer.summary_fitting.write_forked_summary",
            return_value="old conversation summary",
        ),
        patch(
            "zrb.llm.engine.summarizer.history_summarizer.summary_fitting.render_carried_context",
            return_value=None,
        ),
    ):
        new_history = await summarize_history(
            messages, agent=agent, limiter=limiter, force=True
        )

    assert not any("<journal-index>" in message_to_text(m) for m in new_history)
