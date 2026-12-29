"""Tests for retiring on-disk ``core.md`` in favor of runtime projection."""

from __future__ import annotations

import pytest

from zrb.config.config import CFG
from zrb.llm.contracts.memory import paths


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
