"""Tests for the memory-v2 store layout, year rollups, and v1 -> v2 migration."""

from __future__ import annotations

import json
import os
import subprocess

import pytest

from zrb.config.config import CFG
from zrb.llm.capabilities.hook.builtin.memory_week import year_note_request
from zrb.llm.capabilities.prompt.memory_context import render_memory_block
from zrb.llm.capabilities.tool.memory import remember
from zrb.llm.contracts.memory import migrate_v2, paths, render, retention, store
from zrb.llm.contracts.memory.model import (
    KIND_LEARNING,
    Diary,
    WeekNote,
    YearNote,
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
    assert paths.year_dir() == os.path.join(str(v2_store), "journal", "years")
    assert paths.sessions_dir() == os.path.join(str(v2_store), "journal", "sessions")
    gitignore = (v2_store / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "journal/sessions/" in gitignore


def test_year_note_round_trip_and_render(v2_store):
    assert year_error("2025") is None
    assert year_error("25") is not None

    year = YearNote(id="2025", claim="Built core platform.", source="year")
    store.save_year(year)

    assert store.load_year("2025") == year
    assert store.latest_year_note("2026-12-28") == year

    recent = render.render_recent(
        None,
        Diary(id="2026-12-28", claim="Working on v2."),
        [],
        week_note=WeekNote(id="2026-W51", claim="Finished search."),
        year_note=year,
    )
    assert "[journal/years/2025.md]" in recent
    assert "[journal/weeks/2026-W51.md]" in recent
    assert "[journal/days/2026-12-28.md]" in recent


def test_lazy_year_rollup_includes_weeks_and_uncovered_boundary_days(
    v2_store, monkeypatch
):
    monkeypatch.setattr(CFG, "LLM_MEMORY_ENABLED", True, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_REVIEWER_ENABLED", True, raising=False)

    store.save_week(WeekNote(id="2025-W52", claim="Wrapped most of 2025."))
    # 2025-12-24 is covered by 2025-W52 (2025-12-22..2025-12-28); 2025-12-30 belongs
    # to ISO week 2026-W01 and must still be included directly as a day line.
    store.save_diary(Diary(id="2025-12-24", claim="Covered day."))
    store.save_diary(Diary(id="2025-12-30", claim="Cross-year boundary day."))

    year_req = year_note_request("2026-01-10")
    assert year_req is not None
    assert year_req[0] == "2025"
    assert "Wrapped most of 2025." in year_req[1]
    assert "Cross-year boundary day." in year_req[1]
    assert "Covered day." not in year_req[1]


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
    assert retention.prune_receipts(days=1) == []
    assert retention.prune_logs() == []
    assert os.path.isfile(archived)
    assert (v1 / "facts" / "run-black.md").read_text(encoding="utf-8") == v1_before


def test_prepare_auto_migrates_once_and_records_skipped_files(tmp_path, monkeypatch):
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
    # One unreadable file no longer holds the marker back: a re-walk on every
    # start and every locked write is the price, and the claim stays out anyway.
    assert paths.is_v2_converted()
    ledger = os.path.join(v2, paths.STATE_DIR, "migration-skips.json")
    with open(ledger, encoding="utf-8") as handle:
        assert json.load(handle)["skipped"] == [
            "facts/bad-id.md",
            "facts/broken.md",
        ]

    # Fixing them and asking for the migration again imports both, and the
    # ledger is emptied rather than left to name files that now parse.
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
    report = migrate_v2.migrate_v1_to_v2()
    assert report.skipped_files == []
    assert store.load_fact("broken") is not None
    assert store.load_fact("bad-id") is not None
    assert not os.path.exists(ledger)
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


def test_lock_timeout_on_prepare_does_not_let_v2_write_shadow_v1(tmp_path, monkeypatch):
    from contextlib import contextmanager

    from zrb.util.file_lock import FileLockTimeout

    notes = tmp_path / "llm-notes"
    v1 = notes / "memory-v1"
    v2 = notes / "memory-v2"
    (v1 / "facts").mkdir(parents=True)
    (v1 / "facts" / "deploy-port.md").write_text(
        "---\nid: deploy-port\nkind: fact\nclaim: Staging SSH is port 2222.\n"
        "status: active\npin: true\ntags: staging\nupdated: 2026-12-20T10:00:00\n"
        "---\nOriginal body.\n",
        encoding="utf-8",
    )
    (v1 / "facts" / "other-v1.md").write_text(
        "---\nid: other-v1\nkind: fact\nclaim: Other migrated claim.\n"
        "status: active\nupdated: 2026-12-20T10:00:00\n---\n",
        encoding="utf-8",
    )

    monkeypatch.setattr(CFG, "LLM_NOTES_DIR", str(notes), raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_DIR", str(v2), raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_GIT_ENABLED", False, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_LOCK_TIMEOUT", 0.5, raising=False)

    real_lock = store.hold_file_lock
    fail_remaining = {"count": 3}

    @contextmanager
    def flaky_lock(path, timeout=30.0):
        if fail_remaining["count"] > 0:
            fail_remaining["count"] -= 1
            raise FileLockTimeout(path, timeout)
        with real_lock(path, timeout=timeout):
            yield

    monkeypatch.setattr(store, "hold_file_lock", flaky_lock)

    # 1. Startup times out waiting for the lock: read degrades cleanly, no write happens.
    paths.prepare()
    assert not paths.is_v2_converted()
    assert store.load_fact("deploy-port") is None

    # 2. A write while lock is still held (both prepare + locked time out) is refused.
    refused = remember("deploy-port", "Staging SSH is port 2223.")
    assert "lock was not free" in refused
    assert store.load_fact("deploy-port") is None

    # 3. Exact race: prepare() times out once, then store.locked() acquires the lock.
    # store.locked() must run v1->v2 migration BEFORE yielding to Remember so v1
    # metadata (pin, tags) and sibling v1 facts are never shadowed or skipped.
    fail_remaining["count"] = 1
    remember("deploy-port", "Staging SSH is port 2223.")
    assert paths.is_v2_converted()
    updated = store.load_fact("deploy-port")
    assert updated is not None
    assert updated.claim == "Staging SSH is port 2223."
    assert updated.pin is True
    assert updated.tags == ("staging",)
    assert store.load_fact("other-v1") is not None


def test_v2_second_startup_does_not_run_legacy_fit_core(tmp_path, monkeypatch):
    """After lossless v1->v2 migration, Startup 2 must not fall back to legacy migrate."""
    notes = tmp_path / "llm-notes"
    v1 = notes / "memory-v1"
    v2 = notes / "memory-v2"
    (v1 / "facts").mkdir(parents=True)
    for idx in range(3):
        (v1 / "facts" / f"pin-{idx}.md").write_text(
            f"---\nid: pin-{idx}\nkind: fact\nclaim: Long pinned claim number {idx}.\n"
            "status: active\npin: true\nupdated: 2026-12-20T10:00:00\n---\n",
            encoding="utf-8",
        )
    monkeypatch.setattr(CFG, "LLM_NOTES_DIR", str(notes), raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_DIR", str(v2), raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_GIT_ENABLED", False, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_CORE_MAX_CHARS", 60, raising=False)

    paths.prepare()
    assert paths.is_v2_converted()
    assert not paths.should_convert()

    # Startup 2 must keep every migrated pin untouched.
    paths.prepare()
    for idx in range(3):
        fact = store.load_fact(f"pin-{idx}")
        assert fact is not None and fact.pin is True


def test_v2_migration_preserves_fields_checks_stems_and_counts_accurately(
    tmp_path, monkeypatch
):
    notes = tmp_path / "llm-notes"
    v1 = notes / "memory-v1"
    v2 = notes / "memory-v2"
    for sub in ("facts", "diary", "week"):
        (v1 / sub).mkdir(parents=True)
    (v1 / "facts" / "scoped-sched.md").write_text(
        "---\nid: scoped-sched\nkind: fact\nclaim: Monday deploy check.\n"
        "scope: project:Work/Acme\nwhen: Monday, *-12\nuntil: 2027-06-01\n"
        "status: active\nupdated: 2026-12-20T10:00:00\n---\n",
        encoding="utf-8",
    )
    (v1 / "facts" / "mismatch.md").write_text(
        "---\nid: different-id\nkind: fact\nclaim: Mismatched stem.\n"
        "status: active\nupdated: 2026-12-20T10:00:00\n---\n",
        encoding="utf-8",
    )
    (v1 / "diary" / "2026-12-20.md").write_text(
        "---\nid: 2026-12-21\nkind: diary\nclaim: Wrong day stem.\n"
        "status: active\nupdated: 2026-12-20T18:00:00\n---\n",
        encoding="utf-8",
    )
    (v1 / "week" / "2026-W51.md").write_text(
        "---\nid: 2026-W52\nkind: week\nclaim: Wrong week stem.\n"
        "status: active\nupdated: 2026-12-21T09:00:00\n---\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(CFG, "LLM_NOTES_DIR", str(notes), raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_DIR", str(v2), raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_GIT_ENABLED", False, raising=False)

    first = migrate_v2.migrate_v1_to_v2(str(v1), dry_run=False)
    assert first.facts_migrated == 1
    assert first.days_migrated == 0
    assert first.weeks_migrated == 0
    assert sorted(first.skipped_files) == [
        "diary/2026-12-20.md",
        "facts/mismatch.md",
        "week/2026-W51.md",
    ]
    assert paths.is_v2_converted()
    fact = store.load_fact("scoped-sched")
    assert fact is not None
    assert fact.scope == "work/acme"
    assert fact.when == ("mon", "*-12")
    assert fact.until == "2027-06-01"

    # Re-run and dry-run after migration report zero newly migrated entries.
    rerun_dry = migrate_v2.migrate_v1_to_v2(str(v1), dry_run=True)
    assert rerun_dry.facts_migrated == 0
    rerun = migrate_v2.migrate_v1_to_v2(str(v1), dry_run=False)
    assert rerun.facts_migrated == 0

    # Once mismatched files are fixed, explicit default-layout migration marks v2 converted.
    (v1 / "facts" / "mismatch.md").unlink()
    (v1 / "diary" / "2026-12-20.md").unlink()
    (v1 / "week" / "2026-W51.md").unlink()
    clean = migrate_v2.migrate_v1_to_v2(str(v1), dry_run=False)
    assert clean.skipped_files == []
    assert paths.is_v2_converted()
