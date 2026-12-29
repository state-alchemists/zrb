"""Tests for the memory-v2 store layout, month/year rollups, and v1 -> v2 migration."""

from __future__ import annotations

import os
import subprocess

import pytest

from zrb.config.config import CFG
from zrb.llm.capabilities.hook.builtin.memory_week import (
    month_note_request,
    year_note_request,
)
from zrb.llm.capabilities.prompt.memory_context import render_memory_block
from zrb.llm.capabilities.tool.memory import remember
from zrb.llm.contracts.memory import migrate_v2, paths, render, store
from zrb.llm.contracts.memory.model import (
    KIND_LEARNING,
    Diary,
    MonthNote,
    WeekNote,
    YearNote,
    month_error,
    year_error,
)


@pytest.fixture
def v2_store(tmp_path, monkeypatch):
    notes = tmp_path / "llm-notes"
    root = notes / "memory-v2"
    monkeypatch.setattr(CFG, "LLM_NOTES_DIR", str(notes), raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_DIR", str(root), raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_GIT_ENABLED", False, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_LOCK_TIMEOUT", 2.0, raising=False)
    paths.ensure_store()
    return root


def test_v2_journal_paths_and_gitignore(v2_store):
    assert paths.diary_dir() == os.path.join(str(v2_store), "journal", "days")
    assert paths.week_dir() == os.path.join(str(v2_store), "journal", "weeks")
    assert paths.month_dir() == os.path.join(str(v2_store), "journal", "months")
    assert paths.year_dir() == os.path.join(str(v2_store), "journal", "years")
    assert paths.sessions_dir() == os.path.join(str(v2_store), "journal", "sessions")
    gitignore = (v2_store / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "journal/sessions/" in gitignore


def test_month_and_year_notes_round_trip_and_render(v2_store):
    assert month_error("2026-11") is None
    assert month_error("2026-13") is not None
    assert year_error("2025") is None
    assert year_error("25") is not None

    month = MonthNote(id="2026-11", claim="Shipped v2 foundation.", source="month")
    year = YearNote(id="2025", claim="Built core platform.", source="year")
    store.save_month(month)
    store.save_year(year)

    assert store.load_month("2026-11") == month
    assert store.load_year("2025") == year
    assert store.latest_month_note("2026-12-28") == month
    assert store.latest_year_note("2026-12-28") == year

    recent = render.render_recent(
        None,
        Diary(id="2026-12-28", claim="Working on v2."),
        [],
        week_note=WeekNote(id="2026-W51", claim="Finished search."),
        month_note=month,
        year_note=year,
    )
    assert "[journal/years/2025.md]" in recent
    assert "[journal/months/2026-11.md]" in recent
    assert "[journal/weeks/2026-W51.md]" in recent
    assert "[journal/days/2026-12-28.md]" in recent


def test_lazy_month_and_year_rollup_requests(v2_store, monkeypatch):
    monkeypatch.setattr(CFG, "LLM_MEMORY_ENABLED", True, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_REVIEWER_ENABLED", True, raising=False)

    store.save_week(WeekNote(id="2026-W47", claim="Migrated search."))
    store.save_month(MonthNote(id="2025-12", claim="Wrapped 2025."))

    month_req = month_note_request("2026-12-05")
    assert month_req is not None
    assert month_req[0] == "2026-11"
    assert "Migrated search." in month_req[1]

    year_req = year_note_request("2026-01-10")
    assert year_req is not None
    assert year_req[0] == "2025"
    assert "Wrapped 2025." in year_req[1]


def test_lossless_v1_to_v2_migration_and_dry_run(tmp_path, monkeypatch):
    notes = tmp_path / "llm-notes"
    v1 = notes / "memory-v1"
    v2 = notes / "memory-v2"
    for sub in ("facts", "diary", "week", "log", "journal/sessions"):
        (v1 / sub).mkdir(parents=True)

    (v1 / "facts" / "run-black.md").write_text(
        "---\nid: run-black\nkind: learning\nclaim: Run black first.\n"
        "status: active\npin: true\ntags: style\ncues: pyproject.toml\n"
        "evidence: sess-1, sess-2\nupdated: 2026-12-20T10:00:00\n---\nBody.\n",
        encoding="utf-8",
    )
    (v1 / "diary" / "2026-12-20.md").write_text(
        "---\nid: 2026-12-20\nkind: diary\nclaim: Good day.\nhandover: Check PR.\n"
        "status: active\nupdated: 2026-12-20T18:00:00\n---\nBody.\n",
        encoding="utf-8",
    )
    (v1 / "week" / "2026-W51.md").write_text(
        "---\nid: 2026-W51\nkind: week\nclaim: Busy week.\nstatus: active\n"
        "updated: 2026-12-21T09:00:00\n---\n",
        encoding="utf-8",
    )
    (v1 / "log" / "2024-01-01.md").write_text(
        "# 2024-01-01\n- 10:00 — Ran tests. (zrb)\n",
        encoding="utf-8",
    )
    pending_receipt = (
        "---\nid: abc123def4567890\ndate: 2026-12-28\nstatus: pending\n---\n"
        "## Turn 1\nUser asked to check deploy.\n"
    )
    (v1 / "journal" / "sessions" / "abc123def4567890.md").write_text(
        pending_receipt, encoding="utf-8"
    )
    v1_before = (v1 / "facts" / "run-black.md").read_text(encoding="utf-8")

    monkeypatch.setattr(CFG, "LLM_NOTES_DIR", str(notes), raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_DIR", str(v2), raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_GIT_ENABLED", False, raising=False)

    dry = migrate_v2.migrate_v1_to_v2(str(v1), dry_run=True)
    assert dry.facts_migrated == 1
    assert dry.days_migrated == 1
    assert dry.weeks_migrated == 1
    assert dry.sessions_migrated == 1
    assert dry.logs_archived == 1
    assert not (v2 / "facts" / "run-black.md").exists()

    report = migrate_v2.migrate_v1_to_v2(str(v1), dry_run=False)
    assert report.facts_migrated == 1
    assert report.sessions_migrated == 1
    migrated = store.load_fact("run-black")
    assert migrated is not None
    assert migrated.kind == KIND_LEARNING
    assert migrated.pin is True
    assert migrated.evidence == "sess-1, sess-2"
    assert store.load_diary("2026-12-20") is not None
    assert store.load_week("2026-W51") is not None
    migrated_receipt = paths.session_path("abc123def4567890")
    assert os.path.isfile(migrated_receipt)
    assert store.read_document(migrated_receipt) == pending_receipt
    archived = paths.archive_path("2024-01-01-v1-log")
    assert os.path.isfile(archived)
    assert not os.path.exists(paths.session_path("2024-01-01-v1-log"))
    assert store.prune_receipts(days=1) == []
    assert store.prune_logs() == []
    assert os.path.isfile(archived)
    assert (v1 / "facts" / "run-black.md").read_text(encoding="utf-8") == v1_before


def test_prepare_auto_migrates_under_single_lock_and_retries_skipped_files(
    tmp_path, monkeypatch
):
    notes = tmp_path / "llm-notes"
    v1 = notes / "memory-v1"
    v2 = notes / "memory-v2"
    (v1 / "facts").mkdir(parents=True)
    (v1 / "facts" / "good.md").write_text(
        "---\nid: good\nkind: fact\nclaim: Good fact.\nstatus: active\n"
        "updated: 2026-12-20T10:00:00\n---\n",
        encoding="utf-8",
    )
    broken = v1 / "facts" / "broken.md"
    broken.write_bytes(b"\xff\xfeinvalid utf8")
    bad_id = v1 / "facts" / "bad-id.md"
    bad_id.write_text(
        "---\nid: deploy/prod\nkind: fact\nclaim: Path-shaped id.\nstatus: active\n"
        "updated: 2026-12-20T10:00:00\n---\n",
        encoding="utf-8",
    )

    monkeypatch.setattr(CFG, "LLM_NOTES_DIR", str(notes), raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_DIR", str(v2), raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_GIT_ENABLED", True, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_LOCK_TIMEOUT", 1.0, raising=False)

    paths.prepare()
    assert store.load_fact("good") is not None
    assert not paths.is_v2_converted()

    broken.write_text(
        "---\nid: broken\nkind: fact\nclaim: Fixed fact.\nstatus: active\n"
        "updated: 2026-12-20T10:00:00\n---\n",
        encoding="utf-8",
    )
    bad_id.write_text(
        "---\nid: bad-id\nkind: fact\nclaim: Fixed id.\nstatus: active\n"
        "updated: 2026-12-20T10:00:00\n---\n",
        encoding="utf-8",
    )
    paths.prepare()
    assert store.load_fact("broken") is not None
    assert store.load_fact("bad-id") is not None
    assert paths.is_v2_converted()
    tracked = subprocess.run(
        ["git", "ls-files"], cwd=str(v2), capture_output=True, text=True, check=True
    ).stdout
    assert "facts/good.md" in tracked
    assert "journal/sessions/" not in tracked


def test_explicit_v1_memory_dir_preserves_v1_layout(tmp_path, monkeypatch):
    notes = tmp_path / "llm-notes"
    v1 = notes / "memory-v1"
    for sub in ("facts", "diary", "week"):
        (v1 / sub).mkdir(parents=True)
    (v1 / "diary" / "2026-12-20.md").write_text(
        "---\nid: 2026-12-20\nkind: diary\nclaim: Old v1 day.\n"
        "status: active\nupdated: 2026-12-20T18:00:00\n---\n",
        encoding="utf-8",
    )
    (v1 / "week" / "2026-W51.md").write_text(
        "---\nid: 2026-W51\nkind: week\nclaim: Old v1 week.\n"
        "status: active\nupdated: 2026-12-21T09:00:00\n---\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(CFG, "LLM_NOTES_DIR", str(notes), raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_DIR", str(v1), raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_GIT_ENABLED", False, raising=False)

    paths.prepare()
    assert paths.is_v1_layout() is True
    assert paths.diary_dir() == os.path.join(str(v1), "diary")
    assert paths.week_dir() == os.path.join(str(v1), "week")
    assert not os.path.exists(os.path.join(str(v1), "journal", "days"))
    assert store.load_diary("2026-12-20") is not None
    assert store.load_week("2026-W51") is not None
    monkeypatch.setattr(CFG, "LLM_MEMORY_ENABLED", True, raising=False)
    with store.as_of("2026-12-20"):
        v1_block = render_memory_block() or ""
    assert "`diary/<date>.md`" in v1_block
    assert "[diary/2026-12-20.md]" in v1_block
    assert "journal/days/" not in v1_block
    monkeypatch.setattr(CFG, "LLM_MEMORY_REVIEWER_ENABLED", True, raising=False)
    assert month_note_request("2027-01-05") is None
    assert year_note_request("2027-01-05") is None


def test_v2_contract_and_diary_errors_use_journal_days_paths(v2_store, monkeypatch):
    monkeypatch.setattr(CFG, "LLM_MEMORY_ENABLED", True, raising=False)
    store.save_diary(Diary(id="2026-12-28", claim="V2 day.", body="Initial body."))
    with store.as_of("2026-12-28"):
        block = render_memory_block() or ""
    assert "`journal/days/<date>.md`" in block
    assert "[journal/days/2026-12-28.md" in block
    assert "`diary/<date>.md`" not in block

    stale = remember(
        "2026-12-28",
        "Updated claim.",
        kind="diary",
        body="New body.",
        body_digest="wrongdigest",
    )
    assert "`journal/days/2026-12-28.md`" in stale
    assert "`diary/2026-12-28.md`" not in stale
