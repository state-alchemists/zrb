"""Every turn that ends, completed or cancelled, ends what its recall surfaced."""

from datetime import datetime, timedelta

import pytest

from zrb.config.config import CFG
from zrb.llm.capabilities.hook.builtin.memory_reviewer import (
    create_completed_log_hook,
    create_interrupt_log_hook,
)
from zrb.llm.capabilities.hook.contracts.interface import HookContext
from zrb.llm.capabilities.hook.contracts.types import HookEvent
from zrb.llm.contracts.memory import paths, surface


@pytest.fixture
def store_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(CFG, "LLM_MEMORY_DIR", str(tmp_path / "memory"), raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_ENABLED", True, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_GIT_ENABLED", False, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_LOCK_TIMEOUT", 5.0, raising=False)
    paths.ensure_store()
    return tmp_path / "memory"


def _context(event_data: dict, reply: str) -> HookContext:
    context = HookContext(
        event=HookEvent.STOP, event_data=event_data, cwd="/home/gofrendi/zrb"
    )
    context.last_assistant_message = reply
    return context


def _completed(reply: str, **extra) -> HookContext:
    return _context({"memory_due": True, **extra}, reply)


@pytest.mark.asyncio
async def test_a_cancelled_turn_ends_what_its_recall_surfaced(store_dir):
    """Without the boundary, a later reply naming the claim is credited to it."""
    surface.record_surfaced(["deploy-api"], surface.SOURCE_RECALL)
    await create_interrupt_log_hook()(_context({"turn_cancelled": True}, ""))
    await create_completed_log_hook()(_completed("Now deploy-api, for another reason."))
    assert surface.summarize().cited == 0


@pytest.mark.asyncio
async def test_a_completed_turn_credits_the_claim_its_reply_named(store_dir):
    surface.record_surfaced(["deploy-api"], surface.SOURCE_RECALL)
    await create_completed_log_hook()(_completed("Per deploy-api, the port is 2222."))
    assert surface.summarize().cited == 1


@pytest.mark.asyncio
async def test_a_sub_agent_reply_leaves_the_parent_surface_pending(store_dir):
    """The sub-agent shares the conversation key; its reply is not the parent's."""
    surface.record_surfaced(["deploy-api"], surface.SOURCE_RECALL)
    await create_completed_log_hook()(_completed("unrelated", nested_run=True))
    await create_completed_log_hook()(_completed("Per deploy-api, port 2222."))
    assert surface.summarize().cited == 1


@pytest.mark.asyncio
async def test_a_late_boundary_leaves_the_next_prompts_recall_alone(store_dir):
    """The background hook can land after the next prompt's recall has written.

    Stamped with the turn's end, it neither credits nor clears that recall.
    """
    ended = datetime.now().astimezone()
    surface.record_surfaced(
        ["deploy-api"], surface.SOURCE_RECALL, at=ended - timedelta(seconds=5)
    )
    surface.record_surfaced(
        ["staging-port"], surface.SOURCE_RECALL, at=ended + timedelta(seconds=1)
    )
    await create_completed_log_hook()(
        _completed("Per deploy-api, done.", turn_ended_at=ended.isoformat())
    )
    later = (ended + timedelta(seconds=30)).isoformat()
    await create_completed_log_hook()(
        _completed("staging-port, as recalled.", turn_ended_at=later)
    )
    assert surface.summarize().cited == 2


@pytest.mark.asyncio
async def test_a_late_cancel_leaves_the_next_prompts_recall_alone(store_dir):
    """The cancel's Stop carries the moment of the cut, as a completed turn's does."""
    cut = datetime.now().astimezone()
    surface.record_surfaced(
        ["deploy-api"], surface.SOURCE_RECALL, at=cut - timedelta(seconds=5)
    )
    surface.record_surfaced(
        ["staging-port"], surface.SOURCE_RECALL, at=cut + timedelta(seconds=1)
    )
    await create_interrupt_log_hook()(
        _context({"turn_cancelled": True, "turn_ended_at": cut.isoformat()}, "")
    )
    later = (cut + timedelta(seconds=30)).isoformat()
    await create_completed_log_hook()(
        _completed("staging-port, as recalled.", turn_ended_at=later)
    )
    assert surface.summarize().cited == 1
