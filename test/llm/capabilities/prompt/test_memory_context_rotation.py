"""Loop rotation scoping, session pinning, and atomic state persistence."""

from __future__ import annotations

import json
import threading

import pytest

from zrb.config.config import CFG
from zrb.llm.capabilities.hook.builtin.memory_cue import cue_text
from zrb.llm.capabilities.hook.builtin.memory_recall import recall_text
from zrb.llm.capabilities.prompt.memory_context import (
    get_core_claims,
    note_claims_shown,
    render_memory_block,
    reset_shown_after_compaction,
    shown_claim_ids,
)
from zrb.llm.contracts.memory import paths, store
from zrb.llm.contracts.memory.model import KIND_LOOP, Fact
from zrb.llm.contracts.shared.ambient_state import current_chat_session_id


@pytest.fixture
def store_dir(tmp_path, monkeypatch):
    root = tmp_path / "memory"
    monkeypatch.setattr(CFG, "LLM_MEMORY_DIR", str(root), raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_ENABLED", True, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_GIT_ENABLED", False, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_LOCK_TIMEOUT", 5.0, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_SCOPE", "*", raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_CORE_MAX_CHARS", 180, raising=False)
    paths.ensure_store()
    return root


def _save_loop(fact_id: str, claim: str, *, scope: str = "*", cue: str = "") -> None:
    store.save_fact(
        Fact(
            id=fact_id,
            claim=claim,
            kind=KIND_LOOP,
            scope=scope,
            cues=(cue,) if cue else (),
            updated="2026-12-28T10:00:00",
        )
    )


def test_post_render_rotation_does_not_suppress_unshown_loops_in_same_session(
    store_dir,
):
    for idx in range(4):
        _save_loop(
            f"loop-{idx}",
            f"Pending follow-up item number {idx} with detail.",
            cue=f"target-{idx}",
        )

    tok_a = current_chat_session_id.set("session-a")
    try:
        before_core = get_core_claims()
        block = render_memory_block(record=True)
        assert block is not None
        # Rotation advanced for the next session, but THIS session's core claims
        # stay pinned to the window it actually rendered.
        after_core = get_core_claims()
        assert after_core == before_core

        unshown = [f"loop-{idx}" for idx in range(4) if f"loop-{idx}" not in after_core]
        assert unshown
        target_idx = int(unshown[0].split("-")[1])
        # Recall and cue hooks can still surface loops from the next window.
        recalled = recall_text(f"check target-{target_idx} pending follow-up")
        assert unshown[0] in recalled
    finally:
        current_chat_session_id.reset(tok_a)

    # A fresh session sees the rotated next window.
    tok_b = current_chat_session_id.set("session-b")
    try:
        next_core = get_core_claims()
        assert next_core != before_core
        assert any(cid in next_core for cid in unshown)
    finally:
        current_chat_session_id.reset(tok_b)


def test_global_and_project_scopes_rotate_independently(store_dir, monkeypatch):
    monkeypatch.setattr(CFG, "LLM_MEMORY_CORE_MAX_CHARS", 260, raising=False)
    for idx in range(4):
        _save_loop(
            f"g-loop-{idx}",
            f"Global open loop number {idx} waiting.",
            scope="*",
        )
        _save_loop(
            f"a-loop-{idx}",
            f"Alpha project open loop {idx} waiting.",
            scope="org/alpha",
        )
        _save_loop(
            f"b-loop-{idx}",
            f"Beta project open loop {idx} waiting.",
            scope="org/beta",
        )

    # Session 1 on org/alpha renders first window for global and org/alpha.
    monkeypatch.setattr(CFG, "LLM_MEMORY_SCOPE", "org/alpha", raising=False)
    tok = current_chat_session_id.set("alpha-1")
    try:
        block_a1 = render_memory_block(record=True) or ""
        core_a1 = get_core_claims()
    finally:
        current_chat_session_id.reset(tok)

    # Session 2 on org/alpha advances org/alpha's window independently.
    tok = current_chat_session_id.set("alpha-2")
    try:
        block_a2 = render_memory_block(record=True) or ""
        core_a2 = get_core_claims()
    finally:
        current_chat_session_id.reset(tok)

    alpha_shown_1 = {cid for cid in core_a1 if cid.startswith("a-loop-")}
    alpha_shown_2 = {cid for cid in core_a2 if cid.startswith("a-loop-")}
    assert alpha_shown_1 and alpha_shown_2
    assert alpha_shown_1 != alpha_shown_2
    assert block_a1 != block_a2

    # org/beta has not rotated yet, so its first session still starts at offset 0.
    monkeypatch.setattr(CFG, "LLM_MEMORY_SCOPE", "org/beta", raising=False)
    tok = current_chat_session_id.set("beta-1")
    try:
        core_b1 = get_core_claims()
    finally:
        current_chat_session_id.reset(tok)

    rotation_path = paths.state_path("loop-rotation")
    with open(rotation_path, encoding="utf-8") as f:
        rotation = json.load(f)
    assert "org/alpha" in rotation.get("scopes", {})
    assert "org/beta" not in rotation.get("scopes", {})
    assert any(cid.startswith("b-loop-") for cid in core_b1)


def test_compaction_without_carried_block_clears_core_claims(store_dir):
    _save_loop("loop-0", "Pending task zero.", cue="task-zero")
    tok = current_chat_session_id.set("compact-drop")
    try:
        assert render_memory_block(record=True) is not None
        assert "loop-0" in get_core_claims()

        reset_shown_after_compaction(block_carried=False)
        assert get_core_claims() == frozenset()
        assert shown_claim_ids() == frozenset()
        assert "loop-0" in cue_text({"path": "/work/task-zero/file.py"})
    finally:
        current_chat_session_id.reset(tok)


def test_concurrent_state_and_rotation_writes_never_leave_corrupt_json(store_dir):
    for idx in range(6):
        _save_loop(f"loop-{idx}", f"Concurrent loop number {idx} detail.")
    errors: list[Exception] = []
    barrier = threading.Barrier(4)

    def worker(worker_id: int) -> None:
        tok = current_chat_session_id.set("shared-session")
        try:
            barrier.wait()
            for step in range(10):
                note_claims_shown([f"claim-{worker_id}-{step}"])
                render_memory_block(record=True)
                shown_claim_ids()
        except Exception as exc:
            errors.append(exc)
        finally:
            current_chat_session_id.reset(tok)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert errors == []
    state_dir = store_dir / ".state"
    for entry in state_dir.iterdir():
        if entry.suffix == ".json":
            json.loads(entry.read_text(encoding="utf-8"))
        assert not entry.name.endswith(".tmp")
