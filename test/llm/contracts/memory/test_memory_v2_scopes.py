"""Tests for hierarchical memory scopes, two-tier projection, and scope isolation."""

from __future__ import annotations

import pytest

from zrb.config.config import CFG
from zrb.llm.capabilities.hook.builtin.memory_cue import cue_text
from zrb.llm.capabilities.hook.builtin.memory_recall import recall_text
from zrb.llm.capabilities.prompt.memory_context import (
    get_core_claims,
    render_memory_block,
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

    # Relative workspace roots resolve relative to home (~), while relative cwd
    # resolves against the current working directory.
    fake_home = tmp_path / "home"
    home_proj = fake_home / "work" / "acme" / "api"
    home_proj.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("USERPROFILE", str(fake_home))
    monkeypatch.chdir(fake_home)
    monkeypatch.setattr(CFG, "LLM_MEMORY_WORKSPACE_ROOTS", "work", raising=False)
    assert resolve_active_scope("work/acme/api") == "acme/api"
    monkeypatch.setattr(CFG, "LLM_MEMORY_WORKSPACE_ROOTS", "", raising=False)
    assert resolve_active_scope(str(home_proj)) == "work/acme/api"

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
    # Multiple projects can share the global daily narrative while keeping
    # their handovers, facts, and log lines strictly isolated per scope.
    assert "Remembered" in remember(
        "2026-12-20",
        "Worked across repos.",
        kind="diary",
        body="Morning on other/repo, afternoon on bsim/umg.",
        handover="Other repo private handover.",
        scope="other/repo",
    )
    assert "Remembered" in remember(
        "2026-12-20",
        kind="diary",
        handover="BSIM private handover.",
        scope="bsim/umg",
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
            claim="Other pinned invariant with secret password.",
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

    # Switch to bsim/umg: SearchMemory(scope="all") and retired search isolate
    # other/repo facts and logs, and handovers match only bsim/umg.
    monkeypatch.setattr(CFG, "LLM_MEMORY_SCOPE", "bsim/umg", raising=False)
    assert "No claim matches" in search_memory(
        "secret password", scope="all", purpose="check scope"
    )
    assert "No claim matches" in search_memory(
        "hotfix secret token", scope="all", purpose="check scope"
    )
    assert store.recent_log_lines(4, day="2026-12-20", active_scope="bsim/umg") == []
    _, matched_scope, handover_text = store.latest_scoped_handover(
        "2026-12-21", "bsim/umg"
    )
    assert matched_scope == "bsim/umg"
    assert handover_text == "BSIM private handover."

    # Retiring other-pinned keeps it isolated in scope="retired".
    assert "Forgot" in forget("other-pinned", "wrong", purpose="retire")
    assert "No claim matches" in search_memory(
        "secret password", scope="retired", purpose="check retired"
    )

    # `/usage` snapshot counts inherited facts for the active scope and global diary days.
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


def test_recall_and_cue_pass_cwd_when_checking_core_claims(
    scope_store, tmp_path, monkeypatch
):
    """Scoped pins already in `cwd`'s core must not be re-offered by recall or cue."""
    ws = tmp_path / "workspace"
    proj_a = ws / "org" / "proj-a"
    proj_a.mkdir(parents=True)
    monkeypatch.setattr(CFG, "LLM_MEMORY_WORKSPACE_ROOTS", str(ws), raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_SCOPE", "", raising=False)
    store.save_fact(
        Fact(
            id="alpha-svc-rule",
            claim="The alpha-svc service uses port 8443.",
            pin=True,
            scope="org/proj-a",
            cues=("alpha-svc",),
            updated="2026-12-28T10:00:00",
        )
    )

    assert "alpha-svc-rule" in get_core_claims(cwd=str(proj_a))
    assert recall_text("check alpha-svc port", cwd=str(proj_a)) == ""
    assert cue_text({"path": "/work/alpha-svc/app.py"}, cwd=str(proj_a)) == ""


def test_measure_scoped_tier_budget_matches_two_tier_split():
    g_fact = Fact(id="g-pin", claim="Global rule.", pin=True, scope="*")
    p_fact = Fact(id="p-pin", claim="Project rule.", pin=True, scope="org/app")
    cap = 260

    # Single populated tier gets the full cap.
    g_len, g_limit = render.measure_scoped_tier_budget(
        g_fact,
        [g_fact],
        cap,
        active_scope="org/app",
        measure_core=render.render_widest_core,
    )
    assert g_limit == cap
    assert g_len == len(render.render_widest_core([g_fact]))

    # Both tiers populated splits (cap - 2) across global and project tiers.
    _, g_half = render.measure_scoped_tier_budget(
        g_fact,
        [g_fact, p_fact],
        cap,
        active_scope="org/app",
        measure_core=render.render_widest_core,
    )
    _, p_half = render.measure_scoped_tier_budget(
        p_fact,
        [g_fact, p_fact],
        cap,
        active_scope="org/app",
        measure_core=render.render_widest_core,
    )
    assert g_half == (cap - 2) // 2
    assert p_half == (cap - 2) - g_half
