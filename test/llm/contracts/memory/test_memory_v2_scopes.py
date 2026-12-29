"""Tests for hierarchical memory scopes, two-tier projection, and scope isolation."""

from __future__ import annotations

import pytest

from zrb.config.config import CFG
from zrb.llm.capabilities.hook.builtin.memory_cue import cue_text
from zrb.llm.capabilities.hook.builtin.memory_recall import recall_text
from zrb.llm.capabilities.prompt.memory_context import (
    render_memory_block,
    render_memory_delta,
)
from zrb.llm.capabilities.tool.memory import forget, remember, search_memory
from zrb.llm.contracts.memory import delta, paths, render, store
from zrb.llm.contracts.memory.model import Diary, Fact
from zrb.llm.contracts.memory.scope import (
    GLOBAL_SCOPE,
    is_scope_inherited,
    normalize_scope,
    resolve_active_scope,
    scope_ancestors,
    scope_error,
)
from zrb.llm.orchestration.custom_command.usage.memory import read_snapshot


@pytest.fixture
def scope_store(tmp_path, monkeypatch):
    root = tmp_path / "memory"
    monkeypatch.setattr(CFG, "LLM_MEMORY_DIR", str(root), raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_ENABLED", True, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_GIT_ENABLED", False, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_CORE_MAX_CHARS", 4000, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_SCOPE", "", raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_WORKSPACE_ROOTS", "", raising=False)
    paths.ensure_store()
    return root


def test_scope_normalization_inheritance_and_resolution(tmp_path, monkeypatch):
    assert normalize_scope("") == GLOBAL_SCOPE
    assert normalize_scope("global") == GLOBAL_SCOPE
    assert normalize_scope("project:Work/Acme/Payments/") == "work/acme/payments"
    assert scope_ancestors("work/acme/payments") == (
        "*",
        "work",
        "work/acme",
        "work/acme/payments",
    )
    assert is_scope_inherited("*", "work/acme/payments")
    assert is_scope_inherited("work/acme", "work/acme/payments")
    assert not is_scope_inherited("other/repo", "work/acme/payments")
    assert scope_error("work/acme") is None
    assert scope_error("../escape") is not None

    proj = tmp_path / "workspace" / "bsim" / "umg"
    proj.mkdir(parents=True)
    monkeypatch.setattr(CFG, "LLM_MEMORY_SCOPE", "", raising=False)
    monkeypatch.setattr(
        CFG,
        "LLM_MEMORY_WORKSPACE_ROOTS",
        f"{tmp_path / 'other-root'}, {tmp_path / 'workspace'}",
        raising=False,
    )
    assert resolve_active_scope(str(proj)) == "bsim/umg"

    (tmp_path / "workspace" / "bsim" / ".zrb-scope").write_text(
        "org/bsim\n", encoding="utf-8"
    )
    assert resolve_active_scope(str(proj)) == "org/bsim"

    monkeypatch.setattr(CFG, "LLM_MEMORY_SCOPE", "explicit/override", raising=False)
    assert resolve_active_scope(str(proj)) == "explicit/override"


def test_two_tier_projection_and_scoped_handovers(scope_store, monkeypatch):
    monkeypatch.setattr(CFG, "LLM_MEMORY_SCOPE", "bsim/umg", raising=False)
    store.save_fact(Fact(id="g-pref", claim="Prefer concise replies.", pin=True))
    store.save_fact(
        Fact(id="org-rule", claim="BSIM deploys via CI.", pin=True, scope="bsim")
    )
    store.save_fact(
        Fact(id="umg-rule", claim="UMG uses port 8080.", pin=True, scope="bsim/umg")
    )
    store.save_fact(
        Fact(id="other-rule", claim="Other secret.", pin=True, scope="other/repo")
    )
    diary = Diary(
        id="2026-12-28",
        claim="Worked across repos.",
        handover="Global handover.",
        handovers={
            "*": "Global scoped handover.",
            "bsim": "Org BSIM handover.",
            "bsim/umg": "Finish UMG migration.",
            "other/repo": "Other.",
        },
    )
    assert diary.handover_for_scope("bsim/umg") == ("bsim/umg", "Finish UMG migration.")
    assert diary.handover_for_scope("bsim/other") == ("bsim", "Org BSIM handover.")
    assert diary.handover_for_scope("unrelated/repo") == (
        "*",
        "Global scoped handover.",
    )
    store.save_diary(diary)
    with store.as_of("2026-12-28"):
        block = render_memory_block() or ""

    assert "## Always\n- Prefer concise replies. [g-pref]" in block
    assert "## Always — bsim/umg" in block
    assert "org-rule" in block
    assert "umg-rule" in block
    assert "other-rule" not in block
    assert "Finish UMG migration." in block
    assert "Other." not in block


def test_recall_cue_and_search_memory_isolate_scopes(scope_store, monkeypatch):
    monkeypatch.setattr(CFG, "LLM_MEMORY_SCOPE", "bsim/umg", raising=False)
    store.save_fact(
        Fact(
            id="other-secret",
            claim="Other repo uses ledger-core on port 9999.",
            scope="other/repo",
            cues=("ledger-core",),
        )
    )
    store.save_fact(
        Fact(
            id="umg-rule",
            claim="UMG uses ledger-core on port 8080.",
            scope="bsim/umg",
            cues=("ledger-core",),
        )
    )

    recalled = recall_text("check ledger-core port settings")
    assert "umg-rule" in recalled
    assert "other-secret" not in recalled

    out = search_memory("9999", purpose="check port")
    assert "other-secret" not in out
    assert "No claim matches" in out

    out_ok = search_memory("ledger-core", purpose="check port")
    assert "umg-rule" in out_ok
    assert "other-secret" not in out_ok

    cued = cue_text({"path": "/work/ledger-core/app.py"})
    assert "other-secret" not in cued


def test_delta_tombstone_and_runtime_core_and_two_tier_cap(
    scope_store, tmp_path, monkeypatch
):
    monkeypatch.setattr(CFG, "LLM_MEMORY_SCOPE", "bsim/umg", raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_CORE_MAX_CHARS", 260, raising=False)

    # Unrelated scope pins do not consume bsim/umg core capacity.
    for idx in range(4):
        store.save_fact(
            Fact(
                id=f"other-pin-{idx}",
                claim=f"Unrelated repository pinned invariant number {idx}.",
                scope="other/repo",
                pin=True,
            )
        )
    assert "Remembered g-pin" in remember("g-pin", "Global rule.", pin=True, scope="*")
    assert "Remembered p-1" in remember(
        "p-1", "Project invariant one for bsim/umg.", pin=True, scope="bsim/umg"
    )
    # Overflowing the project tier half-cap (130 chars) is refused.
    overflow = remember(
        "p-2",
        "Project invariant two that pushes the project tier past half the core budget.",
        pin=True,
        scope="bsim/umg",
    )
    assert "Nothing was written" in overflow
    assert store.load_fact("p-2") is None

    # Core memory is projected dynamically at runtime; no shared core.md is written.
    assert not (scope_store / "core.md").exists()

    # Writing a pinned fact for a non-inherited scope does not claim it is in current core.
    monkeypatch.setattr(CFG, "LLM_MEMORY_CORE_MAX_CHARS", 1000, raising=False)
    cross_scope = remember(
        "remote-pin",
        "Work acme rule written from bsim/umg.",
        pin=True,
        scope="work/acme",
    )
    assert (
        "stored for scope work/acme, not in the current core (bsim/umg)" in cross_scope
    )
    assert not (scope_store / "core.md").exists()
    projected = render_memory_block(record=False) or ""
    assert "g-pin" in projected
    assert "p-1" in projected
    assert "remote-pin" not in projected
    assert "other-pin-0" not in projected

    # Moving a shown fact to an unrelated scope emits a non-sensitive delta tombstone (no claim text).
    moved = Fact(
        id="p-1",
        claim="Sensitive project secret for other repo.",
        scope="other/repo",
        pin=True,
        updated="2026-12-28T10:00:00",
    )
    plan = delta.plan_delta(
        [moved],
        [render.claim_key(moved)],
        shown_ids=["p-1"],
        active_scope="bsim/umg",
    )
    assert "p-1" in plan.forgotten
    assert "outside scope bsim/umg" in plan.text
    assert "Sensitive project secret" not in plan.text

    # Re-reading frontmatter cache preserves scope across cache reloads.
    other = tmp_path / "other"
    monkeypatch.setattr(CFG, "LLM_MEMORY_DIR", str(other), raising=False)
    paths.ensure_store()
    store.load_facts()
    monkeypatch.setattr(CFG, "LLM_MEMORY_DIR", str(scope_store), raising=False)
    reloaded = store.load_facts(include_bodies=False)
    by_id = {f.id: f for f in reloaded}
    assert by_id["p-1"].scope == "bsim/umg"
    assert by_id["other-pin-0"].scope == "other/repo"


def test_scoped_core_view_never_exceeds_cap_including_headings_and_separator():
    facts = [
        Fact(id="g-1", claim="Global pinned invariant one.", pin=True, scope="*"),
        Fact(id="g-loop", claim="Global open loop one.", kind="loop", scope="*"),
        Fact(
            id="p-1",
            claim="Project pinned invariant one.",
            pin=True,
            scope="org/very-long-project-name",
        ),
        Fact(
            id="p-loop",
            claim="Project open loop one.",
            kind="loop",
            scope="org/very-long-project-name",
        ),
    ]
    for cap in (0, 20, 60, 100, 140, 180, 220, 260, 400):
        view = render.render_scoped_core_view(
            facts,
            cap=cap,
            today="2026-12-28",
            active_scope="org/very-long-project-name",
        )
        assert len(view.text) <= cap, f"cap={cap}, got {len(view.text)}: {view.text!r}"


def test_diary_log_search_and_usage_snapshot_isolate_scopes(scope_store, monkeypatch):
    # Record a scoped diary entry and scoped log line under other/repo.
    monkeypatch.setattr(CFG, "LLM_MEMORY_SCOPE", "other/repo", raising=False)
    assert "Remembered" in remember(
        "2026-12-20",
        "Rotated other repo secret token.",
        kind="diary",
        body="Production database password rotated for other/repo.",
        scope="other/repo",
    )
    store.append_log(
        "Applied other repo hotfix with secret token",
        tags="zrb",
        day="2026-12-20",
        scope="other/repo",
    )
    store.save_fact(
        Fact(
            id="other-pinned",
            claim="Other pinned invariant.",
            pin=True,
            scope="other/repo",
        )
    )
    store.save_fact(
        Fact(
            id="umg-pinned",
            claim="UMG pinned invariant.",
            pin=True,
            scope="bsim/umg",
        )
    )

    # Switch to bsim/umg: SearchMemory(scope="all") and retired search must not leak.
    monkeypatch.setattr(CFG, "LLM_MEMORY_SCOPE", "bsim/umg", raising=False)
    assert "No claim matches" in search_memory(
        "production database password", scope="all", purpose="check scope"
    )
    assert "No claim matches" in search_memory(
        "other repo hotfix", scope="all", purpose="check scope"
    )
    assert store.recent_log_lines(4, day="2026-12-20", active_scope="bsim/umg") == []

    # Retiring the other/repo diary must still stay isolated in scope="retired".
    assert "Forgot" in forget("2026-12-20", "wrong", purpose="retire")
    assert "No claim matches" in search_memory(
        "production database password", scope="retired", purpose="check retired"
    )

    # Establish a bsim/umg baseline, then write today's diary under other/repo:
    # render_memory_delta() must not disclose the unrelated diary claim.
    with store.as_of("2026-12-28"):
        render_memory_block()
        assert "Remembered" in remember(
            "2026-12-28",
            "Production database password rotated for other/repo.",
            kind="diary",
            body="Private rotation details for other/repo.",
            scope="other/repo",
        )
        assert render_memory_delta() is None

        # Attempting to rewrite the other/repo diary from bsim/umg is refused
        # both with explicit scope and when scope is omitted.
        for extra in ({"scope": "bsim/umg"}, {}):
            refused = remember(
                "2026-12-28",
                "BSIM day claim.",
                kind="diary",
                body="BSIM details.",
                body_mode="a",
                **extra,
            )
            assert "nothing was written" in refused.lower()
        unchanged = store.load_diary("2026-12-28")
        assert unchanged is not None and unchanged.scope == "other/repo"

        # Writing a global (`*`) handover onto a project-scoped diary is refused,
        # and even a hand-edited fallback handover cannot leak across scopes.
        assert (
            "nothing was written"
            in remember(
                "2026-12-28",
                kind="diary",
                handover="Should not leak globally.",
                scope="*",
            ).lower()
        )
        assert store.latest_scoped_handover("2026-12-28", "bsim/umg") == (None, "", "")

        # Handover-only update omitting `scope` on other/repo inherits `old.scope`.
        monkeypatch.setattr(CFG, "LLM_MEMORY_SCOPE", "other/repo", raising=False)
        assert "Remembered" in remember(
            "2026-12-28",
            kind="diary",
            handover="Private other/repo deployment details.",
        )
        after_omitted = store.load_diary("2026-12-28")
        assert after_omitted is not None
        assert after_omitted.handover == ""
        assert after_omitted.handover_for_scope("other/repo") == (
            "other/repo",
            "Private other/repo deployment details.",
        )
        assert after_omitted.handover_for_scope("bsim/umg") == ("", "")
        monkeypatch.setattr(CFG, "LLM_MEMORY_SCOPE", "bsim/umg", raising=False)

    # Previous visible diary skips newer diaries from unrelated scopes.
    store.save_diary(
        Diary(id="2026-12-26", claim="BSIM earlier day.", scope="bsim/umg")
    )
    store.save_diary(
        Diary(id="2026-12-27", claim="Other repo yesterday.", scope="other/repo")
    )
    prev = store.latest_diary_before("2026-12-28", active_scope="bsim/umg")
    assert prev is not None and prev.id == "2026-12-26"
    with store.as_of("2026-12-28"):
        block = render_memory_block() or ""
    assert "BSIM earlier day." in block
    assert "Other repo yesterday." not in block

    # `/usage` snapshot counts only inherited facts and diary days for the active scope
    # (2026-12-26 in bsim/umg only — excluding 2026-12-27 and 2026-12-28 in other/repo).
    snapshot = read_snapshot()
    assert snapshot.pinned == 1
    assert snapshot.active == 1
    assert snapshot.diary_days == 1
    expected_view = render.render_scoped_core_view(
        store.load_facts(),
        CFG.LLM_MEMORY_CORE_MAX_CHARS,
        store.today(),
        active_scope="bsim/umg",
    )
    assert snapshot.core_chars == len(expected_view.text)


def test_other_tier_hidden_loop_does_not_block_project_tier_write(
    scope_store, monkeypatch
):
    monkeypatch.setattr(CFG, "LLM_MEMORY_SCOPE", "bsim/umg", raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_CORE_MAX_CHARS", 260, raising=False)
    # Pre-existing global loops exceed the global half-cap (129 chars), so the
    # global CoreView has a hidden loop in its rotating window.
    for idx in range(3):
        store.save_fact(
            Fact(
                id=f"g-loop-{idx}",
                claim=f"Global open loop number {idx} taking extra room.",
                kind="loop",
                scope="*",
                updated=f"2026-12-2{idx}T10:00:00",
            )
        )
    # Adding a project-scoped pin that fits its own half-cap must still succeed.
    res = remember("p-ok", "Short project invariant.", pin=True, scope="bsim/umg")
    assert "Remembered p-ok" in res
    assert store.load_fact("p-ok") is not None

    # Writing to an ancestor scope from a child session validates the active
    # child session's combined project tier (ancestor + child together).
    monkeypatch.setattr(CFG, "LLM_MEMORY_SCOPE", "org/project/service", raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_CORE_MAX_CHARS", 220, raising=False)
    assert "Remembered child-pin" in remember(
        "child-pin",
        "Child service rule taking most of the cap.",
        pin=True,
        scope="org/project/service",
    )
    ancestor_overflow = remember(
        "anc-pin",
        "Ancestor rule pushing child session past cap.",
        pin=True,
        scope="org/project",
    )
    assert "Nothing was written" in ancestor_overflow
    assert store.load_fact("anc-pin") is None


@pytest.mark.asyncio
async def test_scoped_week_and_year_rollups_do_not_leak_across_scopes(
    scope_store, monkeypatch
):
    from unittest.mock import AsyncMock

    from zrb.llm.capabilities.hook.builtin import memory_week

    monkeypatch.setattr(CFG, "LLM_MEMORY_REVIEWER_ENABLED", True, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_SCOPE", "other/repo", raising=False)
    store.save_diary(
        Diary(
            id="2025-12-22",
            claim="Private other/repo ledger rollout.",
            scope="other/repo",
            updated="2025-12-22T18:00:00",
        )
    )
    # Unrelated scope cannot summarize other/repo diaries.
    assert memory_week.week_note_request("2025-12-30", active_scope="bsim/umg") is None
    assert memory_week.year_note_request("2026-01-05", active_scope="bsim/umg") is None

    # Running the hook in other/repo creates scoped week and year notes.
    monkeypatch.setattr(
        memory_week, "_ask_model", AsyncMock(return_value="Other repo secret summary.")
    )
    hook = memory_week.create_week_note_hook()
    with store.as_of("2026-01-02"):
        # 2025-12-22 is in 2025-W52; run week rollup on 2025-12-30 and year rollup on 2026-01-02.
        with store.as_of("2025-12-30"):
            await hook(None)  # type: ignore[arg-type]
        await hook(None)  # type: ignore[arg-type]

    week = store.load_week("2025-W52")
    year = store.load_year("2025")
    assert week is not None and week.scope == "other/repo"
    assert year is not None and year.scope == "other/repo"

    # Switching to bsim/umg hides both other/repo rollups from Recent.
    monkeypatch.setattr(CFG, "LLM_MEMORY_SCOPE", "bsim/umg", raising=False)
    with store.as_of("2026-01-02"):
        bsim_block = render_memory_block(record=False) or ""
    assert "Other repo secret summary." not in bsim_block

    # Inheriting scope (other/repo/sub) still sees both rollups.
    monkeypatch.setattr(CFG, "LLM_MEMORY_SCOPE", "other/repo/sub", raising=False)
    with store.as_of("2026-01-02"):
        child_block = render_memory_block(record=False) or ""
    assert "Other repo secret summary." in child_block
