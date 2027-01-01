"""Tests for receipt distillation, metadata hygiene, legacy merge, scoped loops, and year notes."""

from __future__ import annotations

import asyncio
import json
import logging
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from zrb.config.config import CFG
from zrb.llm.capabilities.hook.builtin import memory_week
from zrb.llm.capabilities.hook.builtin.memory_review_batch import ReviewBatch
from zrb.llm.capabilities.hook.builtin.memory_review_queue import (
    PendingTurn,
    list_pending_keys,
    open_queue,
    open_receipt,
)
from zrb.llm.capabilities.hook.builtin.memory_review_turn import (
    extract_user_prompt_from_turn,
)
from zrb.llm.capabilities.hook.builtin.memory_reviewer_note import create_reviewer_note
from zrb.llm.capabilities.hook.builtin.memory_week import (
    QUOTED_YEAR_DATA_CONTRACT,
    create_week_note_hook,
    year_material,
    year_note_request,
)
from zrb.llm.capabilities.hook.contracts.interface import HookContext, HookResult
from zrb.llm.capabilities.hook.contracts.types import HookEvent
from zrb.llm.contracts.memory import paths, store
from zrb.llm.contracts.memory.model import KIND_LOOP, Diary, Fact, WeekNote
from zrb.llm.contracts.memory.receipt import TurnSection
from zrb.llm.contracts.shared.input_source import INPUT_CHANNEL_KEY, KEYBOARD_INPUT
from zrb.llm.contracts.shared.prompt_text import get_prompt


@pytest.fixture
def store_dir(tmp_path, monkeypatch):
    root = tmp_path / "memory"
    monkeypatch.setattr(CFG, "LLM_MEMORY_DIR", str(root), raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_ENABLED", True, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_REVIEWER_ENABLED", True, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_REVIEWER_BATCH_TURNS", 2, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_GIT_ENABLED", False, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_LOCK_TIMEOUT", 5.0, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_SCOPE", "", raising=False)
    paths.ensure_store()
    return root


@pytest.mark.asyncio
async def test_receipt_distillation_strips_live_context_skips_system_and_hides_queue_state(
    store_dir,
):
    seen: list[HookContext] = []

    async def review(ctx: HookContext) -> HookResult:
        seen.append(ctx)
        return HookResult()

    batch = ReviewBatch(review)
    turn_messages = [
        SimpleNamespace(
            parts=[
                SimpleNamespace(
                    part_kind="user-prompt",
                    content=(
                        "Deploy staging service\n\n"
                        "<live-context>\n<memory>\nsecret\n</memory>\n</live-context>"
                    ),
                )
            ],
            metadata={INPUT_CHANNEL_KEY: KEYBOARD_INPUT.channel},
        ),
        SimpleNamespace(
            parts=[
                SimpleNamespace(part_kind="tool-return", content="ok"),
                SimpleNamespace(
                    part_kind="user-prompt",
                    content="[SYSTEM REMINDER] Wrap up now.",
                ),
            ]
        ),
        SimpleNamespace(
            parts=[SimpleNamespace(part_kind="text", content="Deployed staging.")]
        ),
    ]

    assert extract_user_prompt_from_turn(turn_messages) == "Deploy staging service"

    payload = {
        "turn": turn_messages,
        "turn_started_at": "2026-12-25T09:00:00+07:00",
        "turn_ended_at": "2026-12-25T09:05:00+07:00",
        "memory_due": True,
        "nested_run": False,
    }
    await batch.collect_turn(HookContext(event=HookEvent.STOP, event_data=payload))
    await batch.flush_pending(
        HookContext(event=HookEvent.IDLE, event_data={"nested_run": False})
    )

    assert len(seen) == 1
    receipt_text = "\n".join(seen[0].event_data["receipts"])
    assert "- user: Deploy staging service" in receipt_text
    assert "<live-context>" not in receipt_text
    assert "SYSTEM REMINDER" not in receipt_text
    for internal_field in (
        "- status:",
        "- claim:",
        "- attempts:",
        "waiting:",
        "owner:",
    ):
        assert internal_field not in receipt_text


def test_legacy_pending_json_merges_into_existing_receipt_without_git_commit(
    store_dir, monkeypatch
):
    stem = "abcdef0123456789"
    commits: list[str] = []
    monkeypatch.setattr(store, "git_commit", lambda msg: commits.append(msg))

    # Pre-existing receipt with a newer turn.
    with open_receipt(stem, "existing chat") as queue:
        queue.append(
            PendingTurn(
                section=TurnSection(
                    date="2026-12-25",
                    start="10:00",
                    end="10:05",
                    id="new-turn-1",
                    user="new turn",
                )
            )
        )

    # Legacy JSON file for the same stem arrives alongside it.
    legacy_dir = os.path.join(paths.memory_dir(), paths.STATE_DIR, "pending")
    os.makedirs(legacy_dir, exist_ok=True)
    legacy_path = os.path.join(legacy_dir, f"{stem}.json")
    with open(legacy_path, "w", encoding="utf-8") as f:
        json.dump(
            {
                "name": "legacy chat",
                "cwd": "/work/app",
                "turns": [
                    {
                        "id": "legacy-turn-1",
                        "started_at": "2026-12-24T09:00:00+07:00",
                        "ended_at": "2026-12-24T09:05:00+07:00",
                        "attempts": 0,
                        "messages": [
                            {
                                "parts": [
                                    {"part_kind": "user-prompt", "content": "old turn"}
                                ]
                            }
                        ],
                    }
                ],
            },
            f,
        )

    assert stem in list_pending_keys()
    assert not os.path.exists(legacy_path)
    assert commits == []

    with open_receipt(stem) as queue:
        assert [t.id for t in queue.turns] == ["legacy-turn-1", "new-turn-1"]


def test_reviewer_note_filters_loops_by_active_scope_and_excludes_expired(
    store_dir, tmp_path, monkeypatch
):
    ws = tmp_path / "workspace"
    proj_a = ws / "org" / "proj-a"
    proj_a.mkdir(parents=True)
    monkeypatch.setattr(CFG, "LLM_MEMORY_WORKSPACE_ROOTS", str(ws), raising=False)
    monkeypatch.setattr(store, "today", lambda: "2026-12-28")

    store.save_fact(
        Fact(
            id="global-live",
            claim="Global open loop.",
            kind=KIND_LOOP,
            scope="*",
            updated="2026-12-27T10:00:00",
        )
    )
    store.save_fact(
        Fact(
            id="proj-a-live",
            claim="Project A open loop.",
            kind=KIND_LOOP,
            scope="org/proj-a",
            updated="2026-12-27T10:00:00",
        )
    )
    store.save_fact(
        Fact(
            id="proj-b-other",
            claim="Other project secret loop.",
            kind=KIND_LOOP,
            scope="org/proj-b",
            updated="2026-12-27T10:00:00",
        )
    )
    store.save_fact(
        Fact(
            id="proj-a-expired",
            claim="Expired loop.",
            kind=KIND_LOOP,
            scope="org/proj-a",
            until="2026-12-20",
            updated="2026-12-10T10:00:00",
        )
    )

    note = create_reviewer_note(
        HookContext(event=HookEvent.STOP, event_data={}, cwd=str(proj_a))
    )

    assert "global-live" in note
    assert "proj-a-live" in note
    assert "proj-b-other" not in note
    assert "proj-a-expired" not in note


def test_reviewer_prompt_aligns_transcript_and_receipt_contracts():
    prompt = get_prompt("memory_reviewer")
    assert "single turn's transcript" in prompt
    assert "no tool arguments, tool returns, or stored claim IDs" in prompt


@pytest.mark.asyncio
async def test_year_note_uses_year_prompt_caches_empty_scan_and_has_own_timeout(
    store_dir, monkeypatch
):
    monkeypatch.setattr(store, "today", lambda: "2026-01-05")
    # Empty prior year caches after first check so repeated Stops skip full scans.
    load_weeks_calls = 0
    real_load_week = store.load_week

    def spy_load_week(week_id: str):
        nonlocal load_weeks_calls
        load_weeks_calls += 1
        return real_load_week(week_id)

    monkeypatch.setattr(store, "load_week", spy_load_week)
    assert year_note_request("2026-01-05") is None
    assert year_note_request("2026-01-05") is None
    assert load_weeks_calls == 0

    # Add 2025 week note and 2025-W52 / 2025-12-30 diary; verify year prompt and contract.
    store.save_week(WeekNote(id="2025-W50", claim="Shipped v4.", source="week"))
    store.save_diary(
        Diary(id="2025-12-30", claim="Closed out 2025.", updated="2025-12-30")
    )
    material = year_material("2025")
    assert QUOTED_YEAR_DATA_CONTRACT in material
    assert "2025-W50" in material

    prompts_used: list[str] = []

    def fake_create_agent(**kwargs):
        prompts_used.append(kwargs["system_prompt"])
        agent = MagicMock()
        agent.run = AsyncMock(return_value=MagicMock(output="The year we shipped v4."))
        return agent

    monkeypatch.setattr(memory_week, "create_agent", fake_create_agent)
    monkeypatch.setattr(memory_week, "record_agent_usage", MagicMock())
    monkeypatch.setattr(memory_week, "record_standalone_requests", MagicMock())
    monkeypatch.setattr(
        memory_week,
        "resolve_configured_small_model",
        lambda model=None: model or "small-model",
    )

    await create_week_note_hook()(None)  # type: ignore[arg-type]

    assert get_prompt("memory_year") in prompts_used
    saved_year = store.load_year("2025")
    assert saved_year is not None
    assert saved_year.claim == "The year we shipped v4."


@pytest.mark.asyncio
async def test_year_note_completes_even_when_week_note_times_out(
    store_dir, monkeypatch
):
    # 2026-01-05 is Monday of 2026-W02 -> previous week is 2026-W01 (2025-12-29..2026-01-04).
    monkeypatch.setattr(store, "today", lambda: "2026-01-05")
    monkeypatch.setattr(CFG, "LLM_HOOK_MEMORY_WEEK_TIMEOUT", 1, raising=False)
    store.save_diary(
        Diary(id="2026-01-02", claim="Started January.", updated="2026-01-02")
    )
    store.save_week(WeekNote(id="2025-W50", claim="Shipped v4.", source="week"))

    def fake_create_agent(**kwargs):
        is_year = kwargs["system_prompt"] == get_prompt("memory_year")
        agent = MagicMock()

        async def _run(_material):
            if not is_year:
                await asyncio.sleep(5)
            return MagicMock(output="Year 2025 summary.")

        agent.run = _run
        return agent

    monkeypatch.setattr(memory_week, "create_agent", fake_create_agent)
    monkeypatch.setattr(memory_week, "record_agent_usage", MagicMock())
    monkeypatch.setattr(memory_week, "record_standalone_requests", MagicMock())
    monkeypatch.setattr(
        memory_week,
        "resolve_configured_small_model",
        lambda model=None: model or "small-model",
    )

    await create_week_note_hook()(None)  # type: ignore[arg-type]

    # Week note timed out, yet year note still completed under its own budget.
    assert store.load_week("2026-W01") is None
    saved_year = store.load_year("2025")
    assert saved_year is not None
    assert saved_year.claim == "Year 2025 summary."


@pytest.mark.asyncio
async def test_cancelled_batch_claim_refunds_attempts_and_does_not_blame_unstarted(
    store_dir, monkeypatch
):
    monkeypatch.setattr(CFG, "LLM_MEMORY_REVIEWER_BATCH_TURNS", 1, raising=False)
    for label in ("first", "second"):
        with open_queue("default", "chat") as queue:
            queue.append(
                PendingTurn(
                    section=TurnSection(
                        date="2026-12-25", start="09:00", end="09:01", user=label
                    )
                )
            )

    started = asyncio.Event()
    release_gate = asyncio.Event()
    calls: list[int] = []

    async def slow_review(ctx: HookContext) -> HookResult:
        calls.append(1)
        if len(calls) == 1:
            started.set()
            await release_gate.wait()
        return HookResult()

    batch = ReviewBatch(slow_review)
    task = asyncio.create_task(
        batch.flush_pending(HookContext(event=HookEvent.IDLE, event_data={}))
    )
    await asyncio.wait_for(started.wait(), timeout=5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    with open_queue("default") as queue:
        by_text = {t.section.user: t for t in queue.turns}
        # Batch 1 ("first") was in flight when cancelled: keeps attempts=1.
        assert by_text["first"].attempts == 1
        # Batch 2 ("second") never started: attempt refunded to 0.
        assert by_text["second"].attempts == 0
        assert all(t.claim is None for t in queue.turns)


def test_a_failing_year_note_is_reported_rather_than_swallowed(monkeypatch, caplog):
    """One summary raising must not pass for a summary."""

    def _boom(*args, **kwargs):
        raise OSError("provider is down")

    monkeypatch.setattr(memory_week, "week_note_request", lambda *a, **k: None)
    monkeypatch.setattr(memory_week, "year_note_request", _boom)

    with caplog.at_level(logging.WARNING):
        asyncio.run(memory_week.create_week_note_hook()(SimpleNamespace()))

    assert "the year note failed" in caplog.text


def test_the_hook_outlasts_the_longer_of_the_two_notes():
    """The executor cancels the whole hook, so its budget is the larger one."""
    config = memory_week.create_week_note_hook_config()

    assert config.timeout == max(
        CFG.LLM_HOOK_MEMORY_WEEK_TIMEOUT, CFG.LLM_HOOK_MEMORY_YEAR_TIMEOUT
    )
