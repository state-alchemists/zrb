"""Memory v2 store: clean-break layout, hierarchical scope, when/until, rollups and v1 migration."""

import os
from datetime import date

import pytest

from zrb.config.config import CFG
from zrb.llm.capabilities.hook.builtin.memory_week import (
    month_note_request,
    previous_month,
    year_note_request,
)
from zrb.llm.capabilities.prompt.memory_context import (
    render_memory_block,
    render_memory_delta,
)
from zrb.llm.capabilities.tool.memory import remember
from zrb.llm.contracts.memory import migrate_v2, paths, render, schedule, scope, store
from zrb.llm.contracts.memory.model import Diary, Fact, MonthNote, WeekNote, YearNote


@pytest.fixture
def v2_store(tmp_path, monkeypatch):
    notes = tmp_path / "llm-notes"
    v2_dir = notes / "memory-v2"
    monkeypatch.setattr(CFG, "LLM_NOTES_DIR", str(notes), raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_DIR", str(v2_dir), raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_ENABLED", True, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_REVIEWER_ENABLED", True, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_GIT_ENABLED", False, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_LOCK_TIMEOUT", 5.0, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_SCOPE", "*", raising=False)
    paths.ensure_store()
    return v2_dir


def test_default_memory_dir_points_to_memory_v2(tmp_path, monkeypatch):
    notes = tmp_path / "notes"
    monkeypatch.setattr(CFG, "LLM_NOTES_DIR", str(notes), raising=False)
    monkeypatch.setattr(CFG, "DEFAULT_LLM_MEMORY_DIR", "", raising=False)
    monkeypatch.delenv("ZRB_LLM_MEMORY_DIR", raising=False)
    assert os.path.basename(CFG.LLM_MEMORY_DIR) == "memory-v2"


def test_scope_inheritance_and_resolution(tmp_path, monkeypatch):
    assert scope.scope_ancestors("bsim/umg/a-special-umg") == (
        "*",
        "bsim",
        "bsim/umg",
        "bsim/umg/a-special-umg",
    )
    assert scope.is_scope_inherited("bsim/umg", "bsim/umg/a-special-umg")
    assert not scope.is_scope_inherited("other/app", "bsim/umg/a-special-umg")
    assert scope.extract_git_remote_scope("git@github.com:bsim/umg.git") == "bsim/umg"
    assert (
        scope.extract_git_remote_scope("https://github.com/bsim/umg.git") == "bsim/umg"
    )

    project = tmp_path / "work" / "bsim" / "umg"
    project.mkdir(parents=True)
    monkeypatch.setattr(CFG, "LLM_MEMORY_SCOPE", "", raising=False)
    assert (
        scope.resolve_active_scope(
            str(project), workspace_roots=(str(tmp_path / "work"),)
        )
        == "bsim/umg"
    )
    (project / ".zrb-scope").write_text("bsim/umg/special\n", encoding="utf-8")
    assert scope.resolve_active_scope(str(project)) == "bsim/umg/special"


def test_when_and_until_day_granularity_schedule():
    monday = date(2026, 12, 28)
    assert schedule.when_error(["mon", "weekday", "month-end", "2026-12-*"]) is None
    assert schedule.when_error(["not-a-matcher"]) is not None
    assert schedule.until_error("2026-12-31") is None
    assert schedule.until_error("2026-13-40") is not None

    assert schedule.is_when_matching(("mon",), monday)
    assert schedule.is_when_matching(("weekday",), monday)
    assert not schedule.is_when_matching(("weekend",), monday)
    assert schedule.is_when_matching(("2026-12-20..2026-12-31",), monday)
    assert schedule.is_when_matching(("*-12-*",), monday)
    assert not schedule.is_expired("2026-12-28", monday)
    assert schedule.is_expired("2026-12-27", monday)


def test_two_tier_projection_and_active_today_and_expiry(v2_store, monkeypatch):
    monkeypatch.setattr(CFG, "LLM_MEMORY_SCOPE", "bsim/umg", raising=False)
    store.save_fact(
        Fact(
            id="global-pref",
            claim="Prefer diagrams.",
            pin=True,
            scope="*",
            updated="2026-12-28T09:00:00",
        )
    )
    store.save_fact(
        Fact(
            id="umg-rule",
            claim="Special UMG rule.",
            pin=True,
            scope="bsim/umg",
            updated="2026-12-28T09:00:00",
        )
    )
    store.save_fact(
        Fact(
            id="other-rule",
            claim="Other repo rule.",
            pin=True,
            scope="other/repo",
            updated="2026-12-28T09:00:00",
        )
    )
    store.save_fact(
        Fact(
            id="monday-check",
            claim="Run Monday audit.",
            pin=False,
            scope="bsim/umg",
            when=("mon",),
            updated="2026-12-28T09:00:00",
        )
    )
    store.save_fact(
        Fact(
            id="expired-fact",
            claim="Old temporary override.",
            pin=True,
            scope="bsim/umg",
            until="2026-12-20",
            updated="2026-12-10T09:00:00",
        )
    )
    with store.as_of("2026-12-28"):
        block = render_memory_block() or ""
    assert "## Always\n- Prefer diagrams. [global-pref]" in block
    assert "## Always — bsim/umg\n- Special UMG rule. [umg-rule]" in block
    assert "other-rule" not in block
    assert "## Active Today (2026-12-28)" in block
    assert "Run Monday audit. [monday-check]" in block
    assert "expired-fact" not in block

    # Expiring a shown claim emits a tombstone on the next turn's delta
    store.save_fact(
        Fact(
            id="umg-rule",
            claim="Special UMG rule.",
            pin=True,
            scope="bsim/umg",
            until="2026-12-27",
            updated="2026-12-28T10:00:00",
        )
    )
    with store.as_of("2026-12-28"):
        delta_text = render_memory_delta() or ""
    assert "Forget this claim:" in delta_text
    assert "(expired 2026-12-27)" in delta_text


def test_scoped_handovers_do_not_overwrite_each_other(v2_store, monkeypatch):
    remember(
        "2026-12-28",
        "Worked on UMG and Zrb.",
        kind="diary",
        handover="UMG PR needs dual approval.",
        body="09:00 Worked on both repos.",
        scope="bsim/umg",
    )
    remember(
        "2026-12-28",
        None,
        kind="diary",
        handover="Zrb release waiting on green CI.",
        scope="zrb",
    )
    entry = store.load_diary("2026-12-28")
    assert entry is not None
    assert entry.handover_for_scope("bsim/umg/child") == (
        "bsim/umg",
        "UMG PR needs dual approval.",
    )
    assert entry.handover_for_scope("zrb") == (
        "zrb",
        "Zrb release waiting on green CI.",
    )
    monkeypatch.setattr(CFG, "LLM_MEMORY_SCOPE", "bsim/umg", raising=False)
    with store.as_of("2026-12-28"):
        block = render_memory_block() or ""
    assert "UMG PR needs dual approval." in block
    assert "Zrb release waiting" not in block


def test_month_and_year_lazy_rollup_requests_and_rendering(v2_store):
    assert previous_month("2026-01-05") == "2025-12"
    store.save_week(
        WeekNote(id="2025-W50", claim="Shipped v2 foundation.", updated="2025-12-15")
    )
    req = month_note_request("2026-01-05")
    assert req is not None and req[0] == "2025-12"
    assert "Shipped v2 foundation." in req[1]

    store.save_month(
        MonthNote(
            id="2025-12", claim="Completed memory v2 cutover.", updated="2026-01-01"
        )
    )
    assert month_note_request("2026-01-05") is None

    year_req = year_note_request("2026-01-05")
    assert year_req is not None and year_req[0] == "2025"
    assert "Completed memory v2 cutover." in year_req[1]

    store.save_year(YearNote(id="2025", claim="Built Zrb v4.", updated="2026-01-02"))
    recent = render.render_recent(
        None,
        Diary(id="2026-01-05", claim="New year start.", updated="2026-01-05"),
        [],
        month_note=store.latest_month_note("2026-01-05"),
        year_note=store.latest_year_note("2026-01-05"),
    )
    assert "[journal/months/2025-12.md]" in recent
    assert "[journal/years/2025.md]" in recent
    assert "[journal/days/2026-01-05.md]" in recent


def test_lossless_v1_to_v2_migration_never_modifies_v1_or_unpins(tmp_path, monkeypatch):
    notes = tmp_path / "notes"
    v1 = notes / "memory-v1"
    v2 = notes / "memory-v2"
    (v1 / "facts").mkdir(parents=True)
    (v1 / "diary").mkdir(parents=True)
    (v1 / "week").mkdir(parents=True)
    (v1 / "log").mkdir(parents=True)
    (v1 / "facts" / "umg-rule.md").write_text(
        "---\nid: umg-rule\nclaim: UMG needs checks.\nkind: fact\nstatus: active\n"
        "pin: true\ntags: umg, deploy\ncues: ledger-core\nclosed_set: false\n"
        "updated: 2026-12-20T10:00:00\n---\nEvidence body.\n",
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
    (v1 / "log" / "2026-12-20.md").write_text(
        "# 2026-12-20\n- 10:00 — Ran tests. (zrb)\n",
        encoding="utf-8",
    )
    v1_before = (v1 / "facts" / "umg-rule.md").read_text(encoding="utf-8")

    monkeypatch.setattr(CFG, "LLM_NOTES_DIR", str(notes), raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_DIR", str(v2), raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_GIT_ENABLED", False, raising=False)

    dry = migrate_v2.migrate_v1_to_v2(
        str(v1), dry_run=True, scope_map={"umg": "bsim/umg"}
    )
    assert dry.facts_migrated == 1
    assert dry.days_migrated == 1
    assert dry.weeks_migrated == 1
    assert dry.logs_archived == 1
    assert not (v2 / "facts" / "umg-rule.md").exists()

    report = migrate_v2.migrate_v1_to_v2(
        str(v1), dry_run=False, scope_map={"umg": "bsim/umg"}
    )
    assert report.scoped_entries == 1
    migrated_fact = store.load_fact("umg-rule")
    assert migrated_fact is not None
    assert migrated_fact.pin is True
    assert migrated_fact.scope == "bsim/umg"
    assert migrated_fact.cues == ("ledger-core",)
    assert store.load_diary("2026-12-20") is not None
    assert store.load_week("2026-W51") is not None
    assert os.path.isfile(paths.session_path("2026-12-20-v1-log"))
    assert (v1 / "facts" / "umg-rule.md").read_text(encoding="utf-8") == v1_before


def test_prepare_auto_migrates_v1_store_without_nested_lock_timeout(
    tmp_path, monkeypatch
):
    """First use auto-migrates memory-v1 -> memory-v2 under a single file lock."""
    notes = tmp_path / "llm-notes"
    v1 = notes / "memory-v1"
    v2 = notes / "memory-v2"
    (v1 / "facts").mkdir(parents=True)
    (v1 / "facts" / "hello.md").write_text(
        "---\nid: hello\nkind: fact\nclaim: Migrated once.\nstatus: active\n"
        "pin: true\nupdated: 2026-12-20T10:00:00\n---\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(CFG, "LLM_NOTES_DIR", str(notes), raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_DIR", str(v2), raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_GIT_ENABLED", False, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_LOCK_TIMEOUT", 1.0, raising=False)

    paths.prepare()

    assert paths.is_v2_converted()
    migrated = store.load_fact("hello")
    assert migrated is not None
    assert migrated.claim == "Migrated once."
    assert (v1 / "facts" / "hello.md").exists()


def test_active_today_section_respects_core_cap_and_tracks_hidden():
    """Scheduled `Active Today` entries stay inside `cap` and report omitted ones."""
    facts = [
        Fact(
            id=f"mon-task-{idx:02d}",
            claim=f"Monday checklist item number {idx:02d} that must be done.",
            when=("mon",),
        )
        for idx in range(25)
    ]
    view = render.render_scoped_core_view(
        facts,
        active_scope="*",
        cap=400,
        today="2026-12-28",  # Monday
    )
    assert len(view.text) <= 400
    assert "## Active Today (2026-12-28)" in view.text
    assert len(view.shown) >= 1
    assert len(view.hidden) >= 1
    assert len(view.shown) + len(view.hidden) == 25


def test_recall_and_cue_isolate_facts_by_active_scope(tmp_path, monkeypatch):
    """Automatic prompt recall and tool-time cue recall exclude unrelated scopes."""
    from zrb.llm.capabilities.hook.builtin.memory_cue import cue_text
    from zrb.llm.capabilities.hook.builtin.memory_recall import recall_text

    monkeypatch.setattr(
        CFG, "LLM_MEMORY_DIR", str(tmp_path / "memory-v2"), raising=False
    )
    monkeypatch.setattr(CFG, "LLM_MEMORY_ENABLED", True, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_GIT_ENABLED", False, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_SCOPE", "bsim/umg", raising=False)
    paths.ensure_store()

    store.save_fact(
        Fact(
            id="other-repo-rule",
            claim="Other repo uses ledger-core on port 9999.",
            scope="other/repo",
            cues=("ledger-core",),
        )
    )
    store.save_fact(
        Fact(
            id="umg-rule",
            claim="UMG ledger-core runs on port 8080.",
            scope="bsim/umg",
            cues=("ledger-core",),
        )
    )

    recalled = recall_text("check ledger-core deployment settings")
    assert "umg-rule" in recalled
    assert "other-repo-rule" not in recalled

    # Fresh session state for cue_text check
    monkeypatch.setattr(
        CFG, "LLM_MEMORY_DIR", str(tmp_path / "memory-v2-cue"), raising=False
    )
    paths.ensure_store()
    store.save_fact(
        Fact(
            id="other-repo-cue",
            claim="Other repo secret cue.",
            scope="other/repo",
            cues=("ledger-core",),
        )
    )
    store.save_fact(
        Fact(
            id="parent-org-cue",
            claim="BSIM org rule for ledger-core.",
            scope="bsim",
            cues=("ledger-core",),
        )
    )
    cued = cue_text({"path": "/work/ledger-core/app.py"})
    assert "parent-org-cue" in cued
    assert "other-repo-cue" not in cued


def test_auto_migration_leaves_v2_marker_unset_when_v1_files_are_skipped(
    tmp_path, monkeypatch
):
    """Incomplete v1 migration does not write `.version-v2`, so next startup retries."""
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

    monkeypatch.setattr(CFG, "LLM_NOTES_DIR", str(notes), raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_DIR", str(v2), raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_GIT_ENABLED", False, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_LOCK_TIMEOUT", 2.0, raising=False)

    paths.prepare()
    assert store.load_fact("good") is not None
    assert not paths.is_v2_converted()

    # Repair the broken file; next startup retries and completes migration.
    broken.write_text(
        "---\nid: broken\nkind: fact\nclaim: Now readable.\nstatus: active\n"
        "updated: 2026-12-20T10:00:00\n---\n",
        encoding="utf-8",
    )
    paths.prepare()
    assert store.load_fact("broken") is not None
    assert paths.is_v2_converted()


def test_search_memory_tool_filters_hits_and_suggestions_by_active_scope(
    tmp_path, monkeypatch
):
    """`SearchMemory` excludes unrelated project scopes from hits and suggestions."""
    from zrb.llm.capabilities.tool.memory import search_memory

    monkeypatch.setattr(
        CFG, "LLM_MEMORY_DIR", str(tmp_path / "memory-v2"), raising=False
    )
    monkeypatch.setattr(CFG, "LLM_MEMORY_GIT_ENABLED", False, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_SCOPE", "bsim/umg", raising=False)
    paths.ensure_store()

    store.save_fact(
        Fact(
            id="other-secret",
            claim="Other project uses phoenix-db.",
            scope="other/repo",
        )
    )
    store.save_fact(
        Fact(
            id="umg-db",
            claim="UMG uses postgres-core.",
            scope="bsim/umg",
        )
    )

    out = search_memory("phoenix-db", purpose="check db")
    assert "other-secret" not in out
    assert "No claim matches" in out

    out_ok = search_memory("postgres-core", purpose="check db")
    assert "umg-db" in out_ok


def test_remember_core_cap_excludes_unrelated_scopes(tmp_path, monkeypatch):
    """Pinned facts in unrelated scopes do not consume this project's core budget."""
    from zrb.llm.capabilities.tool.memory import remember

    monkeypatch.setattr(
        CFG, "LLM_MEMORY_DIR", str(tmp_path / "memory-v2"), raising=False
    )
    monkeypatch.setattr(CFG, "LLM_MEMORY_GIT_ENABLED", False, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_CORE_MAX_CHARS", 260, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_SCOPE", "bsim/umg", raising=False)
    paths.ensure_store()

    for idx in range(5):
        store.save_fact(
            Fact(
                id=f"other-pin-{idx}",
                claim=f"Unrelated repository pinned invariant number {idx} for other/repo.",
                scope="other/repo",
                pin=True,
            )
        )

    result = remember(
        "umg-pin",
        "UMG deploys on port 8080.",
        pin=True,
        scope="bsim/umg",
    )
    assert "Remembered umg-pin" in result
    assert store.load_fact("umg-pin") is not None


def test_scheduled_pinned_fact_and_loop_only_render_on_matching_days():
    """Pinned facts and open loops carrying `when` are omitted on non-matching days."""
    facts = [
        Fact(
            id="mon-pin",
            claim="Monday release freeze applies.",
            pin=True,
            when=("mon",),
        ),
        Fact(
            id="mon-loop",
            claim="Review Monday deploy checklist.",
            kind="loop",
            when=("mon",),
        ),
    ]

    monday = render.render_scoped_core_view(
        facts, cap=2000, today="2026-12-28", active_scope="*"
    )
    assert "mon-pin" in monday.text
    assert "mon-loop" in monday.text
    assert "## Active Today" not in monday.text

    tuesday = render.render_scoped_core_view(
        facts, cap=2000, today="2026-12-29", active_scope="*"
    )
    assert "mon-pin" not in tuesday.text
    assert "mon-loop" not in tuesday.text


def test_remember_refuses_project_pin_that_overflows_two_tier_half_cap(
    tmp_path, monkeypatch
):
    """A project pin that fits flatly but overflows its two-tier cap is refused."""
    from zrb.llm.capabilities.tool.memory import remember

    monkeypatch.setattr(
        CFG, "LLM_MEMORY_DIR", str(tmp_path / "memory-v2"), raising=False
    )
    monkeypatch.setattr(CFG, "LLM_MEMORY_GIT_ENABLED", False, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_CORE_MAX_CHARS", 260, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_SCOPE", "bsim/umg", raising=False)
    paths.ensure_store()

    # Populate global tier with one short pin so project tier gets cap - cap // 2 = 130 chars.
    assert "Remembered g-pin" in remember("g-pin", "Global rule.", pin=True, scope="*")
    # First project pin fits inside 130 chars.
    assert "Remembered p-1" in remember(
        "p-1", "Project invariant one for bsim/umg.", pin=True, scope="bsim/umg"
    )
    # Second project pin would fit flatly (< 260 total) but overflows the 130-char project tier.
    overflow = remember(
        "p-2",
        "Project invariant two that pushes the project tier past half the core budget.",
        pin=True,
        scope="bsim/umg",
    )
    assert "Nothing was written" in overflow
    assert store.load_fact("p-2") is None


def test_delta_emits_tombstone_when_fact_leaves_active_scope_or_schedule():
    """Previously shown facts leaving scope or schedule emit delta tombstones."""
    from zrb.llm.contracts.memory.delta import plan_delta
    from zrb.llm.contracts.memory.render import claim_key

    moved = Fact(
        id="deploy-rule",
        claim="Use blue/green deploy.",
        scope="other/repo",
        pin=True,
        updated="2026-12-28T10:00:00",
    )
    mon_only = Fact(
        id="mon-rule",
        claim="Monday freeze applies.",
        scope="bsim/umg",
        pin=True,
        when=("mon",),
        updated="2026-12-28T10:00:00",
    )

    known = [claim_key(moved), claim_key(mon_only)]
    plan = plan_delta(
        [moved, mon_only],
        known,
        shown_ids=["deploy-rule", "mon-rule"],
        active_scope="bsim/umg",
        today="2026-12-29",  # Tuesday
    )
    assert "deploy-rule" in plan.forgotten
    assert "mon-rule" in plan.forgotten
    assert "outside scope bsim/umg" in plan.text
    assert "not active today" in plan.text


def test_write_core_excludes_unrelated_scopes_expired_and_unmatched_schedules(
    tmp_path, monkeypatch
):
    """Persisted `core.md` uses the active scope, schedule, and expiry projection."""
    monkeypatch.setattr(
        CFG, "LLM_MEMORY_DIR", str(tmp_path / "memory-v2"), raising=False
    )
    monkeypatch.setattr(CFG, "LLM_MEMORY_GIT_ENABLED", False, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_SCOPE", "bsim/umg", raising=False)
    paths.ensure_store()

    store.save_fact(
        Fact(id="umg-pin", claim="UMG active rule.", scope="bsim/umg", pin=True)
    )
    store.save_fact(
        Fact(id="other-pin", claim="Other repo secret.", scope="other/repo", pin=True)
    )
    store.save_fact(
        Fact(
            id="expired-pin",
            claim="Expired promo.",
            scope="bsim/umg",
            pin=True,
            until="2020-01-01",
        )
    )
    store.save_fact(
        Fact(
            id="sun-pin",
            claim="Sunday only.",
            scope="bsim/umg",
            pin=True,
            when=("sun",),
        )
    )

    with store.as_of("2026-12-28"):  # Monday
        store.write_core()

    content = store.read_document(paths.core_path())
    assert "umg-pin" in content
    assert "other-pin" not in content
    assert "expired-pin" not in content
    assert "sun-pin" not in content
