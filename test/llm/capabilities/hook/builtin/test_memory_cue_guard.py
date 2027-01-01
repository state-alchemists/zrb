"""PreToolUse cue-guard batching, cancellation rollback, and hook-chain short-circuit."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from zrb.config.config import CFG
from zrb.llm.capabilities.hook.builtin.memory_cue import (
    create_cue_guard_hook,
    cue_guard_batch,
    register_cue_hook,
)
from zrb.llm.capabilities.hook.contracts.interface import HookContext, HookResult
from zrb.llm.capabilities.hook.contracts.schema import AgentHookConfig, HookConfig
from zrb.llm.capabilities.hook.contracts.types import HookEvent, HookType
from zrb.llm.capabilities.hook.manager import HookManager
from zrb.llm.capabilities.prompt.memory_context import shown_claim_ids
from zrb.llm.contracts.memory import paths, store
from zrb.llm.contracts.memory.model import Fact
from zrb.llm.contracts.shared.agent_state import override_run_scope
from zrb.llm.engine.agent.run.deferred_calls import process_deferred_requests
from zrb.llm.engine.agent.tool_hooks import fire_pre_tool_use
from zrb.llm.presentation.ui.any_ui import AnyUI


@pytest.fixture
def store_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(CFG, "LLM_MEMORY_DIR", str(tmp_path / "memory"), raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_ENABLED", True, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_TOOL_GUARD_ENABLED", True, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_GIT_ENABLED", False, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_LOCK_TIMEOUT", 5.0, raising=False)
    paths.ensure_store()
    store.save_fact(
        Fact(
            id="special-dirs",
            claim="Two directories are special.",
            cues=("alpha", "beta"),
            closed_set=True,
            updated="2026-12-30T10:00:00",
        )
    )
    return tmp_path / "memory"


@pytest.mark.asyncio
@pytest.mark.parametrize("decision", ["deny", "allow", "ask"])
async def test_earlier_pre_tool_decision_stops_chain_without_burning_cue_shown(
    store_dir, decision
):
    manager = HookManager(search_dirs=[])

    async def earlier_policy(context: HookContext) -> HookResult:
        return HookResult(
            modifications={
                "permissionDecision": decision,
                "permissionDecisionReason": f"policy {decision}",
            }
        )

    manager.add_hook(
        earlier_policy,
        events=[HookEvent.PRE_TOOL_USE],
        config=HookConfig(
            name="earlier-policy",
            events=[HookEvent.PRE_TOOL_USE],
            type=HookType.AGENT,
            config=AgentHookConfig(system_prompt=""),
            priority=100,
        ),
    )
    register_cue_hook(manager)

    results = await manager.execute_hooks(
        HookEvent.PRE_TOOL_USE,
        {},
        tool_name="Edit",
        tool_input={"path": "/work/alpha/settings.py"},
    )

    assert len(results) == (1 if decision == "deny" else 2)
    assert results[0].permission_decision == decision
    assert ("special-dirs" not in shown_claim_ids()) == (decision == "deny")


@pytest.mark.asyncio
async def test_defer_pre_tool_decision_continues_chain_to_cue_guard(store_dir):
    manager = HookManager(search_dirs=[])

    async def defer_hook(context: HookContext) -> HookResult:
        return HookResult(modifications={"permissionDecision": "defer"})

    manager.add_hook(
        defer_hook,
        events=[HookEvent.PRE_TOOL_USE],
        config=HookConfig(
            name="defer-policy",
            events=[HookEvent.PRE_TOOL_USE],
            type=HookType.AGENT,
            config=AgentHookConfig(system_prompt=""),
            priority=100,
        ),
    )
    register_cue_hook(manager)

    results = await manager.execute_hooks(
        HookEvent.PRE_TOOL_USE,
        {},
        tool_name="Edit",
        tool_input={"path": "/work/alpha/settings.py"},
    )

    assert len(results) == 2
    assert results[1].permission_decision == "deny"
    assert "special-dirs" in shown_claim_ids()


@pytest.mark.asyncio
async def test_parallel_batch_denies_all_sibling_mutating_calls_then_allows_next_batch(
    store_dir,
):
    guard = create_cue_guard_hook()

    first = await guard(
        HookContext(
            event=HookEvent.PRE_TOOL_USE,
            event_data={"batch_id": "req-1"},
            tool_name="Edit",
            tool_input={"path": "/work/alpha/a.py"},
        )
    )
    sibling = await guard(
        HookContext(
            event=HookEvent.PRE_TOOL_USE,
            event_data={"batch_id": "req-1"},
            tool_name="Edit",
            tool_input={"path": "/work/beta/b.py"},
        )
    )
    next_round = await guard(
        HookContext(
            event=HookEvent.PRE_TOOL_USE,
            event_data={"batch_id": "req-2"},
            tool_name="Edit",
            tool_input={"path": "/work/beta/b.py"},
        )
    )

    assert first.modifications.get("permissionDecision") == "deny"
    assert sibling.modifications.get("permissionDecision") == "deny"
    assert next_round.modifications == {}


@pytest.mark.asyncio
async def test_deferred_parallel_mutating_calls_are_all_denied_in_same_batch(
    store_dir,
):
    from pydantic_ai import ToolDenied

    manager = HookManager(search_dirs=[])
    register_cue_hook(manager)
    ui = MagicMock(spec=AnyUI)

    call_a = SimpleNamespace(
        tool_name="Edit", args={"path": "/work/alpha/a.py"}, tool_call_id="c1"
    )
    call_b = SimpleNamespace(
        tool_name="Write", args={"path": "/work/beta/b.py"}, tool_call_id="c2"
    )
    deferred = SimpleNamespace(calls=[call_a, call_b], approvals=[])

    results = await process_deferred_requests(deferred, None, ui, manager)
    assert results is not None
    assert isinstance(results.approvals["c1"], ToolDenied)
    assert isinstance(results.approvals["c2"], ToolDenied)

    # Next model response batch allows retry once the model has seen the denials.
    retry_call = SimpleNamespace(
        tool_name="Edit", args={"path": "/work/alpha/a.py"}, tool_call_id="c3"
    )
    retry_deferred = SimpleNamespace(calls=[retry_call], approvals=[])
    retry_results = await process_deferred_requests(
        retry_deferred, lambda call: MagicMock(), ui, manager
    )
    assert retry_results is not None
    assert not isinstance(retry_results.approvals["c3"], ToolDenied)


@pytest.mark.asyncio
async def test_fire_pre_tool_use_parallel_calls_same_step_both_denied_then_allowed(
    store_dir,
):
    from pydantic_ai import ToolReturn

    manager = HookManager(search_dirs=[])
    register_cue_hook(manager)

    with override_run_scope(hook_manager=manager, turn_id="turn-1"):
        ctx_1 = SimpleNamespace(
            tool_call_approved=False, tool_call_id="tc-1", run_step=1, run_id="r1"
        )
        ctx_2 = SimpleNamespace(
            tool_call_approved=False, tool_call_id="tc-2", run_step=1, run_id="r1"
        )
        res_1 = await fire_pre_tool_use("Edit", {"path": "/work/alpha/a.py"}, ctx_1)
        res_2 = await fire_pre_tool_use("Write", {"path": "/work/beta/b.py"}, ctx_2)
        assert isinstance(res_1, ToolReturn)
        assert isinstance(res_2, ToolReturn)

        ctx_next = SimpleNamespace(
            tool_call_approved=False, tool_call_id="tc-3", run_step=2, run_id="r1"
        )
        res_next = await fire_pre_tool_use(
            "Edit", {"path": "/work/alpha/a.py"}, ctx_next
        )
        assert res_next == {"path": "/work/alpha/a.py"}


@pytest.mark.asyncio
async def test_cancelled_guard_batch_rolls_back_shown_claims(store_dir):
    guard = create_cue_guard_hook()

    with pytest.raises(RuntimeError):
        with cue_guard_batch():
            denied = await guard(
                HookContext(
                    event=HookEvent.PRE_TOOL_USE,
                    event_data={},
                    tool_name="Edit",
                    tool_input={"path": "/work/alpha/a.py"},
                )
            )
            assert denied.modifications.get("permissionDecision") == "deny"
            raise RuntimeError("cancelled before reaching model")

    assert "special-dirs" not in shown_claim_ids()
