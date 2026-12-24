"""Every turn that ends, completed or cancelled, ends what its recall surfaced."""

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


@pytest.mark.asyncio
async def test_a_cancelled_turn_ends_what_its_recall_surfaced(store_dir):
    """Without the boundary, a later reply naming the claim is credited to it."""
    surface.record_surfaced(["deploy-api"], surface.SOURCE_RECALL)
    await create_interrupt_log_hook()(_context({"turn_cancelled": True}, ""))
    await create_completed_log_hook()(
        _context({"memory_due": True}, "Now deploy-api, for another reason.")
    )
    assert surface.summarize().cited == 0


@pytest.mark.asyncio
async def test_a_completed_turn_credits_the_claim_its_reply_named(store_dir):
    surface.record_surfaced(["deploy-api"], surface.SOURCE_RECALL)
    await create_completed_log_hook()(
        _context({"memory_due": True}, "Per deploy-api, the port is 2222.")
    )
    assert surface.summarize().cited == 1
