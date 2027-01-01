"""Tests for scope normalization, relative cwd resolution, markers, and handovers."""

from __future__ import annotations

import pytest

from zrb.config.config import CFG
from zrb.llm.contracts.memory import paths, store
from zrb.llm.contracts.memory.model import Diary
from zrb.llm.contracts.memory.scope import (
    GLOBAL_SCOPE,
    extract_git_remote_scope,
    normalize_scope,
    resolve_active_scope,
    scope_error,
)


def test_normalize_scope_handles_project_global_and_dotted_segments():
    assert normalize_scope("project:global") == GLOBAL_SCOPE
    assert normalize_scope("project: GLOBAL ") == GLOBAL_SCOPE
    assert normalize_scope("project:*") == GLOBAL_SCOPE

    assert scope_error("vercel/next.js") is None
    assert scope_error("user/user.github.io") is None
    assert scope_error("org.example/app.v2") is None
    assert scope_error("..") is not None
    assert scope_error("org/../escape") is not None
    assert scope_error("org/foo..bar") is not None
    assert scope_error("org/.hidden") is not None
    assert scope_error("org/trailing.") is not None


def test_extract_git_remote_scope_strips_trailing_slash_and_keeps_dots():
    assert (
        extract_git_remote_scope("https://github.com/vercel/next.js.git/")
        == "vercel/next.js"
    )
    assert (
        extract_git_remote_scope("git@github.com:user/user.github.io.git")
        == "user/user.github.io"
    )
    assert extract_git_remote_scope("https://github.com/org/repo.GIT/") == "org/repo"


def test_relative_cwd_resolves_against_process_cwd_not_home(tmp_path, monkeypatch):
    fake_home = tmp_path / "home"
    work_dir = tmp_path / "current-work"
    sub_proj = work_dir / "team" / "service"
    (fake_home / "team" / "service").mkdir(parents=True)
    sub_proj.mkdir(parents=True)
    (fake_home / "team" / ".zrb-scope").write_text("from-home\n", encoding="utf-8")
    (work_dir / "team" / ".zrb-scope").write_text("from-cwd\n", encoding="utf-8")

    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("USERPROFILE", str(fake_home))
    monkeypatch.chdir(work_dir)
    monkeypatch.setattr(CFG, "LLM_MEMORY_SCOPE", "", raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_WORKSPACE_ROOTS", "", raising=False)

    assert resolve_active_scope("team/service") == "from-cwd"


def test_empty_zrb_scope_file_continues_walking_upward(tmp_path, monkeypatch):
    parent = tmp_path / "org"
    child = parent / "app"
    child.mkdir(parents=True)
    (parent / ".zrb-scope").write_text("work/org\n", encoding="utf-8")
    (child / ".zrb-scope").write_text("   \n\n", encoding="utf-8")

    monkeypatch.setattr(CFG, "LLM_MEMORY_SCOPE", "", raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_WORKSPACE_ROOTS", "", raising=False)

    assert resolve_active_scope(str(child)) == "work/org"


def test_latest_scoped_handover_prefers_project_over_newer_global(
    tmp_path, monkeypatch
):
    root = tmp_path / "memory"
    monkeypatch.setattr(CFG, "LLM_MEMORY_DIR", str(root), raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_GIT_ENABLED", False, raising=False)
    paths.ensure_store()

    store.save_diary(
        Diary(
            id="2026-12-20",
            claim="Worked on UMG.",
            handovers={"bsim/umg": "Finish UMG migration."},
        )
    )
    store.save_diary(
        Diary(
            id="2026-12-21",
            claim="General admin day.",
            handover="Check global inbox.",
        )
    )

    diary, matched_scope, text = store.latest_scoped_handover("2026-12-22", "bsim/umg")
    assert diary is not None and diary.id == "2026-12-20"
    assert matched_scope == "bsim/umg"
    assert text == "Finish UMG migration."

    # An unrelated project with no scoped handover falls back to the global one.
    fallback_diary, fallback_scope, fallback_text = store.latest_scoped_handover(
        "2026-12-22", "other/repo"
    )
    assert fallback_diary is not None and fallback_diary.id == "2026-12-21"
    assert fallback_scope == GLOBAL_SCOPE
    assert fallback_text == "Check global inbox."
