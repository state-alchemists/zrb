"""A session receipt: the page a conversation leaves, and what it may not say."""

import os

import pytest

from zrb.config.config import CFG
from zrb.llm.capabilities.hook.builtin.memory_review_queue import (
    PendingTurn,
    open_queue,
)
from zrb.llm.contracts.memory import paths, store
from zrb.llm.contracts.memory.receipt import (
    MAX_RECEIPT_LINE_CHARS,
    STATUS_CONSOLIDATED,
    STATUS_PENDING,
    SessionReceipt,
    TurnSection,
    clip_line,
)

_KEY = "default"


@pytest.fixture(autouse=True)
def _store(tmp_path, monkeypatch):
    monkeypatch.setattr(CFG, "LLM_MEMORY_DIR", str(tmp_path / "memory"), raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_GIT_ENABLED", False, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_LOCK_TIMEOUT", 5.0, raising=False)
    paths.ensure_store()


def _receipt(status: str = STATUS_PENDING, day: str = "2026-12-25") -> SessionReceipt:
    return SessionReceipt(
        id="abc",
        session="abc",
        date=day,
        status=status,
        waiting=2 if status == STATUS_PENDING else 0,
        owner="1:1.0",
        name="fix the build",
        cwd="/work/zrb",
        turns=[
            TurnSection(
                start="09:58", end="10:00", user="one", agent="ok", tools="Read — 1 ok"
            ),
            TurnSection(start="10:01", end="10:02", user="two"),
        ],
    )


def _write(receipt: SessionReceipt, key: str = _KEY) -> str:
    path = paths.receipt_path(key)
    store.write_document(path, receipt.to_markdown())
    return path


def test_a_receipt_round_trips_through_its_page():
    receipt = _receipt()

    assert SessionReceipt.from_markdown(receipt.to_markdown()) == receipt


def test_a_receipt_naming_no_conversation_is_not_one():
    assert SessionReceipt.from_markdown("---\nid: abc\n---\nbody\n") is None


def test_a_line_is_one_line_and_bounded():
    line = clip_line("first\nsecond " + "x" * (MAX_RECEIPT_LINE_CHARS * 2))

    assert "\n" not in line
    assert len(line) == MAX_RECEIPT_LINE_CHARS


def test_a_waiting_turn_is_written_as_a_pending_section():
    with open_queue(_KEY, "fix the build") as queue:
        queue.append(
            PendingTurn(
                section=TurnSection(
                    date="2026-12-25", start="09:58", end="10:00", user="one"
                ),
                started_at="2026-12-25T09:58:00+07:00",
                ended_at="2026-12-25T10:00:00+07:00",
            )
        )

    with open(paths.receipt_path(_KEY), encoding="utf-8") as f:
        text = f.read()
    assert f"status: {STATUS_PENDING}" in text
    assert "name: fix the build" in text
    assert "## 2026-12-25 09:58\u201310:00" in text


def test_pruning_spares_a_receipt_whose_turn_still_waits():
    old = "2026-01-01"
    pending = _write(_receipt(STATUS_PENDING, day=old))
    consolidated = _write(_receipt(STATUS_CONSOLIDATED, day=old), key="another")

    removed = store.prune_receipts(3)

    assert os.path.exists(pending)
    assert not os.path.exists(consolidated)
    assert removed == [os.path.basename(consolidated)]


def test_pruning_honours_zero_days_as_keep_everything():
    consolidated = _write(_receipt(STATUS_CONSOLIDATED, day="2026-01-01"))

    assert store.prune_receipts(0) == []
    assert os.path.exists(consolidated)


def test_pruning_reads_the_configured_days_when_none_is_given(monkeypatch):
    consolidated = _write(_receipt(STATUS_CONSOLIDATED, day="2026-01-01"))
    monkeypatch.setattr(CFG, "LLM_MEMORY_RECEIPT_RETENTION_DAYS", 3, raising=False)

    assert store.prune_receipts() == [os.path.basename(consolidated)]


def test_session_receipt_writes_and_pruning_are_committed_to_git(tmp_path, monkeypatch):
    """Session receipts under journal/sessions/ belong to the git audit trail."""
    import subprocess

    monkeypatch.setattr(CFG, "LLM_MEMORY_DIR", str(tmp_path / "memory"), raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_GIT_ENABLED", True, raising=False)
    paths.ensure_store()

    with open_queue(_KEY, "git audit") as queue:
        queue.append(
            PendingTurn(
                section=TurnSection(
                    date="2020-01-01", start="09:58", end="10:00", user="hello"
                ),
                started_at="2020-01-01T09:58:00+07:00",
                ended_at="2020-01-01T10:00:00+07:00",
            )
        )

    tracked = subprocess.run(
        ["git", "ls-files"],
        cwd=str(tmp_path / "memory"),
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert "journal/sessions/" in tracked

    with open_queue(_KEY) as queue:
        queue.remove(list(queue.turns))
    removed = store.prune_receipts(days=3)
    assert len(removed) == 1
    status = subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=str(tmp_path / "memory"),
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    assert status == ""


def test_prune_receipts_returns_empty_when_lock_times_out(monkeypatch):
    from contextlib import contextmanager

    from zrb.util.file_lock import FileLockTimeout

    _write(_receipt(status=STATUS_CONSOLIDATED, day="2020-01-01"))

    @contextmanager
    def _contended_lock():
        raise FileLockTimeout("busy")
        yield  # pragma: no cover

    monkeypatch.setattr(store, "locked", _contended_lock)
    assert store.prune_receipts(days=3) == []
