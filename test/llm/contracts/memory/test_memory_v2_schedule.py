"""Tests for day-granularity ``when`` schedules and ``until`` expiry dates."""

from __future__ import annotations

from datetime import date

import pytest

from zrb.config.config import CFG
from zrb.llm.capabilities.hook.builtin.memory_cue import cue_text
from zrb.llm.capabilities.hook.builtin.memory_recall import recall_text
from zrb.llm.capabilities.prompt.memory_context import (
    render_memory_block,
    render_memory_delta,
)
from zrb.llm.capabilities.tool.memory import remember, search_memory
from zrb.llm.contracts.memory import delta, migrate, paths, render, store
from zrb.llm.contracts.memory.model import Fact
from zrb.llm.contracts.memory.schedule import (
    is_expired,
    is_when_matching,
    normalize_when,
    until_error,
    when_error,
)


@pytest.fixture
def schedule_store(tmp_path, monkeypatch):
    root = tmp_path / "memory"
    monkeypatch.setattr(CFG, "LLM_MEMORY_DIR", str(root), raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_ENABLED", True, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_GIT_ENABLED", False, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_CORE_MAX_CHARS", 4000, raising=False)
    paths.ensure_store()
    return root


def test_schedule_validation_normalization_and_matching():
    assert normalize_when(["Monday", "WED", "mon"]) == ("mon", "wed")
    assert when_error(["mon", "weekday", "month-start", "*-12-*"]) is None
    assert when_error(["2026-12", "2026-*-01", "*-02-29", "2024-02-29"]) is None
    assert when_error(["2026-12-20..2026-12-31"]) is None
    assert when_error(["2026-12-31..2026-12-20"]) is not None
    assert when_error(["every-5-mins"]) is not None
    for bad_glob in (
        "2026-99-*",
        "2026-00-*",
        "*-13-*",
        "*-00-*",
        "*-*-00",
        "*-*-32",
        "*-02-30",
        "*-04-31",
        "2026-02-29",
        "2026-02-30",
        "0000-01-*",
    ):
        assert when_error([bad_glob]) is not None, bad_glob
    assert until_error("2026-12-31") is None
    assert until_error("not-a-date") is not None

    monday = date(2026, 12, 28)
    sunday = date(2026, 12, 27)
    assert is_when_matching(("mon",), monday)
    assert not is_when_matching(("mon",), sunday)
    assert is_when_matching(("weekday",), monday)
    assert is_when_matching(("weekend",), sunday)
    assert is_when_matching(("month-end",), date(2026, 12, 30))
    assert is_when_matching(("month-start",), date(2026, 12, 2))
    assert is_when_matching(("*-12-*",), monday)
    assert is_when_matching(("*-12",), date(2026, 12, 1))
    assert not is_when_matching(("*-12",), date(2026, 1, 12))
    assert is_when_matching(("2026-*",), date(2026, 1, 12))
    assert not is_when_matching(("2026-*",), date(2025, 12, 1))
    assert is_when_matching(("*-*-12",), date(2026, 1, 12))
    assert not is_when_matching(("*-*-12",), date(2026, 12, 1))
    assert is_when_matching(("2026-12",), monday)
    assert not is_when_matching(("2026-11",), monday)
    assert is_when_matching(("2026-12-25..2026-12-30",), monday)

    assert not is_expired("2026-12-28", monday)
    assert is_expired("2026-12-27", monday)


def test_active_today_section_respects_cap_and_day_matching(schedule_store):
    store.save_fact(Fact(id="always-rule", claim="Keep PRs small.", pin=True))
    store.save_fact(
        Fact(
            id="monday-check",
            claim="Run Monday dependency audit.",
            when=("mon",),
        )
    )
    store.save_fact(
        Fact(
            id="tuesday-check",
            claim="Run Tuesday release check.",
            when=("tue",),
        )
    )

    # 2026-12-28 is Monday: only monday-check appears in Active Today.
    with store.as_of("2026-12-28"):
        block = render_memory_block() or ""
    assert "## Active Today (2026-12-28)" in block
    assert "monday-check" in block
    assert "tuesday-check" not in block

    # Strict cap: Active Today never pushes CoreView.text past cap, and window note names omissions.
    facts = store.load_facts()
    view = render.render_core_view(facts, cap=80, today="2026-12-28")
    assert len(view.text) <= 80
    assert view.scheduled_hidden and view.scheduled_hidden[0].id == "monday-check"
    note = render.render_window_note(view)
    assert "Active Today shows 0 of 1" in note
    assert "monday-check" in note


def test_until_expiry_filters_core_search_recall_cue_and_emits_delta_tombstone(
    schedule_store,
):
    store.save_fact(
        Fact(
            id="temp-freeze",
            claim="Deploy freeze on billing-api until Friday.",
            pin=True,
            cues=("billing-api",),
            until="2026-12-25",
            updated="2026-12-20T10:00:00",
        )
    )
    store.save_fact(
        Fact(
            id="active-rule",
            claim="Always test billing-api migrations.",
            pin=True,
            cues=("billing-api",),
            until="2027-01-10",
            updated="2026-12-20T10:00:00",
        )
    )

    with store.as_of("2026-12-28"):
        block = render_memory_block() or ""
        assert "active-rule" in block
        assert "temp-freeze" not in block

        recalled = recall_text("check billing-api deploy freeze")
        assert "temp-freeze" not in recalled

        out = search_memory("billing-api", purpose="check freeze")
        assert "active-rule" in out
        assert "temp-freeze" not in out
        # Expired claims must also be excluded from "Did you mean" suggestions.
        miss = search_memory("deploy freeze", purpose="check suggest")
        assert "Did you mean" not in miss
        assert "temp-freeze" not in miss

        cued = cue_text({"path": "/work/billing-api/main.py"})
        assert "temp-freeze" not in cued

    # Delta emits a tombstone once a previously shown fact expires.
    temp = store.load_fact("temp-freeze")
    assert temp is not None
    plan = delta.plan_delta(
        [temp],
        [render.claim_key(temp)],
        shown_ids=["temp-freeze"],
        today="2026-12-28",
    )
    assert "temp-freeze" in plan.forgotten
    assert "expired after 2026-12-25" in plan.text


def test_when_not_matching_today_does_not_leak_in_delta_and_tombstones_next_day(
    schedule_store,
):
    # Shown on Monday (2026-12-28)
    with store.as_of("2026-12-28"):
        assert "Remembered mon-task" in remember(
            "mon-task", "Review Monday metrics.", when=["mon"]
        )
        block = render_memory_block() or ""
        assert "mon-task" in block

        # Writing a Tuesday-only fact on Monday must not leak into Monday's delta.
        assert "Remembered tue-task" in remember(
            "tue-task", "Review Tuesday metrics.", when=["tue"]
        )
        monday_delta = render_memory_delta() or ""
        assert "tue-task" not in monday_delta

    # Crossing midnight to Tuesday retires mon-task from the session and surfaces tue-task.
    with store.as_of("2026-12-29"):
        tuesday_delta = render_memory_delta() or ""
        assert "Forget this claim" in tuesday_delta
        assert "mon-task" in tuesday_delta
        assert "tue-task" in tuesday_delta


def test_remember_validation_and_meta_cache_round_trip(
    schedule_store, tmp_path, monkeypatch
):
    # Cannot combine `when` with `pin=True`, `kind="loop"`, or `kind="diary"`.
    assert (
        "nothing was written"
        in remember("bad-pin", "Pinned schedule.", pin=True, when=["mon"]).lower()
    )
    assert (
        "nothing was written"
        in remember("bad-loop", "Loop schedule.", kind="loop", when=["mon"]).lower()
    )
    assert (
        "nothing was written"
        in remember("2026-12-28", "Day claim.", kind="diary", when=["mon"]).lower()
    )
    assert (
        "nothing was written"
        in remember(
            "2026-12-28", "Day claim.", kind="diary", until="2026-12-31"
        ).lower()
    )

    # Valid scheduled fact with until date round-trips through markdown and meta cache.
    assert "Remembered friday-cut" in remember(
        "friday-cut",
        "Cut weekly release branch on Fridays.",
        when=["Friday"],
        until="2027-03-01",
    )

    # Expired pins do not consume write-time core capacity, while future-expiring pins do.
    monkeypatch.setattr(CFG, "LLM_MEMORY_CORE_MAX_CHARS", 120, raising=False)
    store.save_fact(
        Fact(
            id="old-pin",
            claim="Already expired pinned claim that takes lots of core space.",
            pin=True,
            until="2020-01-01",
        )
    )
    with store.as_of("2026-12-28"):
        assert "Remembered live-pin" in remember(
            "live-pin",
            "Active pinned rule expiring next year.",
            pin=True,
            until="2027-12-31",
        )
        # Adding another pin exceeds cap because live-pin is NOT expired today.
        overflow = remember(
            "second-pin",
            "Another active pinned rule that pushes core past 120 chars.",
            pin=True,
        )
        assert "Nothing was written" in overflow

    # Cold meta-cache reload preserves when and until.
    other = tmp_path / "other"
    monkeypatch.setattr(CFG, "LLM_MEMORY_DIR", str(other), raising=False)
    paths.ensure_store()
    store.load_facts()
    monkeypatch.setattr(CFG, "LLM_MEMORY_DIR", str(schedule_store), raising=False)
    by_id = {f.id: f for f in store.load_facts(include_bodies=False)}
    assert by_id["friday-cut"].when == ("fri",)
    assert by_id["friday-cut"].until == "2027-03-01"


def test_migration_fit_core_ignores_expired_pins(schedule_store, tmp_path, monkeypatch):
    monkeypatch.setattr(CFG, "LLM_MEMORY_CORE_MAX_CHARS", 95, raising=False)
    store.save_fact(
        Fact(
            id="aaa-expired",
            claim="Expired pinned claim that must not count against migration core cap.",
            pin=True,
            until="2020-01-01",
        )
    )
    store.save_fact(
        Fact(
            id="zzz-live",
            claim="Live pinned claim that fits on its own.",
            pin=True,
            until="2027-12-31",
        )
    )
    empty_notes = tmp_path / "empty-notes"
    empty_notes.mkdir()
    with store.as_of("2026-12-28"):
        counts = migrate.migrate(str(empty_notes), dry_run=False)
    assert counts["unpinned"] == 0
    live = store.load_fact("zzz-live")
    assert live is not None and live.pin is True


def test_scheduled_active_today_and_usage_snapshot_respect_scopes_and_expiry(
    schedule_store, monkeypatch
):
    from zrb.llm.orchestration.custom_command.usage.memory import read_snapshot

    monkeypatch.setattr(CFG, "LLM_MEMORY_SCOPE", "work/acme", raising=False)
    store.save_fact(Fact(id="g-pin", claim="Global pin.", pin=True, scope="*"))
    store.save_fact(Fact(id="p-pin", claim="Acme pin.", pin=True, scope="work/acme"))
    store.save_fact(
        Fact(
            id="p-expired",
            claim="Expired acme pin.",
            pin=True,
            scope="work/acme",
            until="2020-01-01",
        )
    )
    store.save_fact(
        Fact(id="g-mon", claim="Global Monday task.", when=("mon",), scope="*")
    )
    store.save_fact(
        Fact(id="p-mon", claim="Acme Monday task.", when=("mon",), scope="work/acme")
    )
    store.save_fact(
        Fact(
            id="other-mon",
            claim="Other repo Monday secret.",
            when=("mon",),
            scope="work/other",
        )
    )

    with store.as_of("2026-12-28"):
        block = render_memory_block(record=False) or ""
        assert block.count("## Active Today (2026-12-28)") == 1
        assert "g-mon" in block
        assert "p-mon" in block
        assert "other-mon" not in block
        assert "p-expired" not in block

        snapshot = read_snapshot()
        assert snapshot.pinned == 2  # g-pin + p-pin (excluding p-expired)
