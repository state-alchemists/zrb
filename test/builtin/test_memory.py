"""Tests for `zrb memory migrate` builtin task output."""

from __future__ import annotations

from unittest import mock

import pytest

from zrb.builtin.memory import migrate_notes
from zrb.config.config import CFG
from zrb.context.shared_context import SharedContext
from zrb.session.session import Session


@pytest.mark.asyncio
async def test_migrate_notes_displays_skipped_files_from_v1_to_v2(
    tmp_path, monkeypatch
):
    notes = tmp_path / "llm-notes"
    v1 = notes / "memory-v1"
    v2 = notes / "memory-v2"
    (v1 / "facts").mkdir(parents=True)
    (v1 / "facts" / "ok.md").write_text(
        "---\nid: ok\nkind: fact\nclaim: Good fact.\nstatus: active\n"
        "updated: 2026-12-20T10:00:00\n---\n",
        encoding="utf-8",
    )
    (v1 / "facts" / "broken.md").write_bytes(b"\xff\xfe invalid utf-8")

    monkeypatch.setattr(CFG, "LLM_NOTES_DIR", str(notes), raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_DIR", str(v2), raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_GIT_ENABLED", False, raising=False)

    session = Session(shared_ctx=SharedContext(), state_logger=mock.MagicMock())
    output = await migrate_notes.async_run(session=session)
    assert "wrote 1 facts" in output
    assert "Skipped 1 file(s): facts/broken.md" in output
