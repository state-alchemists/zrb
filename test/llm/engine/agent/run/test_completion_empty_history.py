"""A retry that emptied the history must send it empty, not the oversized one."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic_ai.messages import ModelRequest, ModelResponse, TextPart, UserPromptPart

from zrb.llm.capabilities.hook.manager import HookManager
from zrb.llm.engine.agent.run import completion
from zrb.llm.engine.agent.run.completion import _recover_from_stream_error
from zrb.llm.engine.agent.run.partial_run import PartialRunAccumulator
from zrb.llm.engine.agent.run.retry_loop import RetryOutcome, RetryState
from zrb.llm.engine.agent.run.turn_cursor import TurnCursor


def _one_turn():
    return [
        ModelRequest(parts=[UserPromptPart(content="big")]),
        ModelResponse(parts=[TextPart(content="reply")]),
    ]


@pytest.mark.asyncio
async def test_context_overflow_retry_keeps_the_emptied_history():
    """One oversized turn: pruning drops it whole, and the retry must send that."""
    cursor = TurnCursor(history=_one_turn(), message="again")

    await _recover_from_stream_error(
        RuntimeError("context length exceeded"),
        RetryState(),
        cursor,
        PartialRunAccumulator(),
        lambda *_: None,
        HookManager(search_dirs=[]),
    )

    assert cursor.history == []


@pytest.mark.asyncio
async def test_retry_without_new_history_keeps_the_current_one(monkeypatch):
    history = _one_turn()
    cursor = TurnCursor(history=history, message="again")
    outcome = RetryOutcome(should_retry=True, new_history=None, new_message="again")
    monkeypatch.setattr(
        completion, "handle_stream_error", AsyncMock(return_value=outcome)
    )

    await _recover_from_stream_error(
        RuntimeError("boom"),
        RetryState(),
        cursor,
        PartialRunAccumulator(),
        lambda *_: None,
        HookManager(search_dirs=[]),
    )

    assert cursor.history is history
