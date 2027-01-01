"""Tests for retiring on-disk ``core.md`` in favor of runtime projection."""

from __future__ import annotations

import shutil
import subprocess

import pytest

from zrb.config.config import CFG
from zrb.llm.contracts.memory import paths, store
from zrb.llm.contracts.memory.model import Fact


@pytest.fixture
def store_dir(tmp_path, monkeypatch):
    root = tmp_path / "memory"
    monkeypatch.setattr(CFG, "LLM_MEMORY_DIR", str(root), raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_GIT_ENABLED", False, raising=False)
    return root


def test_prepare_removes_stale_generated_core_md_but_keeps_unrelated_file(store_dir):
    paths.ensure_store()
    legacy = store_dir / "core.md"
    legacy.write_text("## Always\n- Old claim [old]\n", encoding="utf-8")
    paths.prepare()
    assert not legacy.exists()

    legacy.write_text("# Custom human note\nKeep this.\n", encoding="utf-8")
    paths.prepare()
    assert legacy.exists()


def test_prepare_keeps_core_md_in_v1_rollback_layout(tmp_path, monkeypatch):
    notes = tmp_path / "llm-notes"
    v1 = notes / "memory-v1"
    v1.mkdir(parents=True)
    legacy = v1 / "core.md"
    legacy.write_text("## Always\n- Rollback claim [old]\n", encoding="utf-8")
    monkeypatch.setattr(CFG, "LLM_NOTES_DIR", str(notes), raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_DIR", str(v1), raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_GIT_ENABLED", False, raising=False)

    paths.prepare()
    assert paths.is_v1_layout() is True
    assert legacy.exists()


@pytest.mark.skipif(shutil.which("git") is None, reason="git")
def test_prepare_commits_tracked_legacy_core_deletion_cleanly(tmp_path, monkeypatch):
    root = tmp_path / "memory"
    monkeypatch.setattr(CFG, "LLM_MEMORY_DIR", str(root), raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_GIT_ENABLED", True, raising=False)
    paths.ensure_store()
    store.save_fact(Fact(id="alpha", claim="Alpha.", updated=store.now()))
    store.git_commit("remember: alpha")

    # Simulate an older store repo that tracked core.md alongside an untracked file.
    legacy = root / "core.md"
    legacy.write_text("## Always\n- Alpha. [alpha]\n", encoding="utf-8")
    subprocess.run(["git", "add", "core.md"], cwd=str(root), check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=test",
            "-c",
            "user.email=test@localhost",
            "commit",
            "-q",
            "-m",
            "legacy core",
        ],
        cwd=str(root),
        check=True,
    )
    (root / "untracked.txt").write_text("keep untracked\n", encoding="utf-8")

    paths.prepare()
    assert not legacy.exists()
    tracked = subprocess.run(
        ["git", "ls-files"], cwd=str(root), capture_output=True, text=True, check=True
    ).stdout
    assert "core.md" not in tracked
    assert "untracked.txt" not in tracked
    status = subprocess.run(
        ["git", "status", "--short"],
        cwd=str(root),
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert "core.md" not in status
