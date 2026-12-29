"""A receipt is distilled before it reaches the store: no arguments, no results.

The transcript is where secrets and machine output arrive; the receipt is
committed, so what a call was may not travel there. Driven through the real
registration, so the turn takes the path a chat's Stop takes.
"""

import pytest
from pydantic_ai.messages import (
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)

from zrb.llm.capabilities.hook.contracts.types import HookEvent
from zrb.llm.contracts.memory import paths

from .test_memory_review_batch import (  # noqa: F401 (fixtures are collected here)
    _fire,
    _manager,
    _memory_on,
    _Reviews,
    reviews,
)

_KEY = "default"
_SECRET = "hunter2"


def _payload() -> dict:
    """A turn that called a tool, whose call and return both carry a secret."""
    return {
        "turn": [
            ModelRequest(parts=[UserPromptPart(content="deploy it")]),
            ModelResponse(
                parts=[
                    TextPart(content="Deploying now.\nThen I will check it."),
                    ToolCallPart(
                        tool_name="Shell",
                        args={"command": f"export TOKEN={_SECRET}"},
                        tool_call_id="call-1",
                    ),
                ]
            ),
            ModelRequest(
                parts=[
                    ToolReturnPart(
                        tool_name="Shell",
                        content=f"{_SECRET} was exported",
                        tool_call_id="call-1",
                    )
                ]
            ),
        ],
        "turn_started_at": "2026-12-25T09:59:00+07:00",
        "turn_ended_at": "2026-12-25T10:00:00+07:00",
        "memory_due": True,
        "nested_run": False,
    }


@pytest.mark.asyncio
async def test_a_written_receipt_holds_no_tool_arguments_or_results(
    reviews, monkeypatch
):
    manager = _manager(reviews, 3, monkeypatch)

    await _fire(manager, HookEvent.STOP, _payload())

    with open(paths.receipt_path(_KEY), encoding="utf-8") as f:
        text = f.read()
    # Neither the call's arguments nor the return's content reached the page.
    assert _SECRET not in text
    assert "- user: deploy it" in text
    # The first line only: a receipt says what happened, not every word of it.
    assert "- agent: Deploying now." in text
    assert "- tools: Shell \u2014 1 ok" in text


@pytest.mark.asyncio
async def test_the_reviewer_reads_the_page_the_store_keeps(reviews, monkeypatch):
    manager = _manager(reviews, 3, monkeypatch)

    await _fire(manager, HookEvent.STOP, _payload())
    await _fire(manager, HookEvent.IDLE, {})

    (context,) = reviews.runs
    (receipt,) = context.event_data["receipts"]
    with open(paths.receipt_path(_KEY), encoding="utf-8") as f:
        page = f.read()
    # The reviewer reads the turn as the page filed it, not a second rendering.
    assert "- user: deploy it" in receipt and "- user: deploy it" in page
    assert _SECRET not in receipt
