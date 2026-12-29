"""Tests for ambient session/worktree/hook cwd propagation in scope resolution."""

from __future__ import annotations

import pytest

from zrb.config.config import CFG
from zrb.llm.capabilities.hook.builtin.memory_cue import cue_text
from zrb.llm.capabilities.hook.builtin.memory_recall import recall_text
from zrb.llm.capabilities.hook.builtin.memory_review_batch import ReviewBatch
from zrb.llm.capabilities.hook.contracts.interface import HookContext, HookResult
from zrb.llm.capabilities.hook.contracts.types import HookEvent
from zrb.llm.capabilities.hook.manager.manager import HookManager
from zrb.llm.capabilities.prompt.memory_context import render_memory_block
from zrb.llm.capabilities.tool.memory import remember, search_memory
from zrb.llm.contracts.memory import paths, store
from zrb.llm.contracts.memory.scope import in_scope_cwd, resolve_active_scope
from zrb.llm.contracts.shared.ambient_state import (
    get_active_worktree,
    in_working_dir,
    set_active_worktree,
)


@pytest.fixture
def isolated_workspace(tmp_path, monkeypatch):
    root = tmp_path / "memory"
    app_dir = tmp_path / "app"
    repo_a = tmp_path / "workspace" / "acme"
    repo_b = tmp_path / "workspace" / "other"
    for directory in (app_dir, repo_a, repo_b):
        directory.mkdir(parents=True)
    (repo_a / ".zrb-scope").write_text("work/acme\n", encoding="utf-8")
    (repo_b / ".zrb-scope").write_text("work/other\n", encoding="utf-8")

    monkeypatch.chdir(app_dir)
    monkeypatch.setattr(CFG, "LLM_MEMORY_DIR", str(root), raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_ENABLED", True, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_GIT_ENABLED", False, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_SCOPE", "", raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_WORKSPACE_ROOTS", "", raising=False)
    paths.ensure_store()
    return app_dir, repo_a, repo_b


def test_session_working_dir_isolates_tools_block_recall_and_cue(isolated_workspace):
    _app_dir, repo_a, repo_b = isolated_workspace

    # Process cwd is /app, yet each session binds its own working directory.
    with in_scope_cwd(str(repo_a)):
        assert resolve_active_scope() == "work/acme"
        reply = remember(
            "acme-port",
            "Acme uses port 9001.",
            pin=True,
            cues=["acme-service"],
            scope="work/acme",
        )
        assert "in the core" in reply
        assert "Remembered" in remember(
            "2026-12-28",
            "Acme release day.",
            kind="diary",
            body="Deployed acme service.",
            handover="Verify acme alerts.",
            scope="work/acme",
        )

    diary = store.load_diary("2026-12-28")
    assert diary is not None
    assert diary.handover_for_scope("work/acme") == ("work/acme", "Verify acme alerts.")

    # Session B in /workspace/other does not see Session A's fact via search,
    # memory block, automatic recall, or tool cue, and writing a work/acme fact
    # from Session B reports it as outside work/other's core.
    with in_working_dir(str(repo_b)):
        assert resolve_active_scope() == "work/other"
        assert "acme-port" not in search_memory("9001")
        assert "acme-port" not in (render_memory_block(record=False) or "")
        assert "acme-port" not in recall_text("check acme-service")
        assert "acme-port" not in cue_text({"service": "acme-service"})
        cross = remember(
            "acme-port-2",
            "Another acme rule.",
            pin=True,
            scope="work/acme",
        )
        assert "not in the current core (work/other)" in cross

    # Session A sees its own fact across all paths.
    with in_working_dir(str(repo_a)):
        assert "acme-port" in search_memory("9001")
        assert "acme-port" in (render_memory_block(record=False) or "")


def test_active_worktree_drives_scope_when_no_explicit_cwd_is_bound(isolated_workspace):
    _app_dir, repo_a, _repo_b = isolated_workspace
    previous = get_active_worktree()
    set_active_worktree(str(repo_a))
    try:
        assert resolve_active_scope() == "work/acme"
        reply = remember(
            "wt-fact", "Worktree-scoped rule.", pin=True, scope="work/acme"
        )
        assert "in the core" in reply
        assert "wt-fact" in search_memory("Worktree-scoped")
    finally:
        set_active_worktree(previous)


@pytest.mark.asyncio
async def test_hook_manager_and_review_batch_bind_context_cwd_for_tools(
    isolated_workspace,
):
    _app_dir, repo_a, _repo_b = isolated_workspace
    seen_scopes: list[str] = []

    async def probe_hook(_context: HookContext) -> HookResult:
        seen_scopes.append(resolve_active_scope())
        remember(
            "hook-fact", "Written inside hook.", pin=True, scope=resolve_active_scope()
        )
        return HookResult()

    manager = HookManager()
    manager.registry.add_hook(probe_hook, events=[HookEvent.STOP])
    await manager.execute_hooks(event=HookEvent.STOP, event_data={}, cwd=str(repo_a))
    assert seen_scopes == ["work/acme"]
    hook_fact = store.load_fact("hook-fact")
    assert hook_fact is not None and hook_fact.scope == "work/acme"

    # ReviewBatch binds context.cwd when invoking the reviewer so reviewer tools
    # resolve the session's repository scope rather than the process cwd.
    reviewed_scopes: list[str] = []

    async def fake_review(_ctx: HookContext) -> HookResult:
        reviewed_scopes.append(resolve_active_scope())
        remember(
            "replay-fact",
            "Written during replayed review.",
            scope=resolve_active_scope(),
        )
        return HookResult(success=True)

    from pydantic_ai.messages import ModelRequest, UserPromptPart

    batch = ReviewBatch(fake_review)
    ctx = HookContext(
        event=HookEvent.STOP,
        event_data={
            "turn": [ModelRequest(parts=[UserPromptPart(content="Note acme rule.")])],
            "turn_started_at": "2026-12-28T09:59:00+07:00",
            "turn_ended_at": "2026-12-28T10:00:00+07:00",
        },
        cwd=str(repo_a),
    )
    previous_batch_turns = CFG.LLM_MEMORY_REVIEWER_BATCH_TURNS
    CFG.LLM_MEMORY_REVIEWER_BATCH_TURNS = 1
    try:
        await batch.collect_turn(ctx)
    finally:
        CFG.LLM_MEMORY_REVIEWER_BATCH_TURNS = previous_batch_turns
    assert reviewed_scopes == ["work/acme"]
    replay_fact = store.load_fact("replay-fact")
    assert replay_fact is not None and replay_fact.scope == "work/acme"


@pytest.mark.asyncio
async def test_live_context_and_flush_pending_honor_turn_and_receipt_cwd(
    isolated_workspace, tmp_path
):
    from types import SimpleNamespace

    from zrb.llm.capabilities.prompt.live_context.context import (
        render_live_context,
        render_live_context_async,
    )
    from zrb.llm.contracts.memory.model import Fact
    from zrb.llm.contracts.shared.ambient_state import (
        get_current_working_dir,
        set_current_working_dir,
    )

    _app_dir, repo_a, repo_b = isolated_workspace
    store.save_fact(
        Fact(id="acme-only", claim="Acme secret.", pin=True, scope="work/acme")
    )
    store.save_fact(
        Fact(id="other-only", claim="Other secret.", pin=True, scope="work/other")
    )

    # Even with a stale deleted active_worktree and process cwd = /app,
    # render_live_context(_async) with cwd=repo_a injects work/acme only.
    prev_wt = get_active_worktree()
    prev_cwd = get_current_working_dir()
    set_active_worktree(str(tmp_path / "deleted-worktree"))
    ctx_obj = SimpleNamespace(
        input=SimpleNamespace(session="sess-live", interactive=True)
    )
    try:
        rendered = render_live_context(ctx_obj, inject_memory=True, cwd=str(repo_a))  # type: ignore[arg-type]
        assert "Acme secret." in rendered
        assert "Other secret." not in rendered
        assert get_active_worktree() == ""

        rendered_async = await render_live_context_async(
            ctx_obj, inject_memory=False, cwd=str(repo_a)  # type: ignore[arg-type]
        )
        assert "Other secret." not in rendered_async
    finally:
        set_active_worktree(prev_wt)
        set_current_working_dir(prev_cwd)

    # Queuing a turn in repo_a (batch_turns=3 so it waits) and flushing later
    # from repo_b must still review under the receipt's recorded repo_a cwd.
    flushed_scopes: list[str] = []

    async def capture_review(_ctx: HookContext) -> HookResult:
        flushed_scopes.append(resolve_active_scope())
        return HookResult(success=True)

    from pydantic_ai.messages import ModelRequest, UserPromptPart

    batch = ReviewBatch(capture_review)
    prev_batch_turns = CFG.LLM_MEMORY_REVIEWER_BATCH_TURNS
    CFG.LLM_MEMORY_REVIEWER_BATCH_TURNS = 3
    try:
        await batch.collect_turn(
            HookContext(
                event=HookEvent.STOP,
                event_data={
                    "turn": [
                        ModelRequest(parts=[UserPromptPart(content="Queued in acme.")])
                    ],
                    "turn_started_at": "2026-12-28T09:59:00+07:00",
                    "turn_ended_at": "2026-12-28T10:00:00+07:00",
                },
                cwd=str(repo_a),
            )
        )
        assert flushed_scopes == []
        await batch.flush_pending(
            HookContext(event=HookEvent.IDLE, event_data={}, cwd=str(repo_b))
        )
    finally:
        CFG.LLM_MEMORY_REVIEWER_BATCH_TURNS = prev_batch_turns
    assert flushed_scopes == ["work/acme"]
