"""A session receipt: the page a conversation leaves, and what it may not say."""

import os

import pytest

from zrb.config.config import CFG
from zrb.llm.capabilities.hook.builtin.memory_review_queue import (
    PendingTurn,
    open_queue,
)
from zrb.llm.contracts.memory import paths, retention, store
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


def test_turn_section_round_trips_partial_and_empty_timestamps():
    """Undated, date-only, start-only, and end-only sections never lose fields."""
    turns = [
        TurnSection(date="", start="", end="", user="undated turn"),
        TurnSection(date="2026-05-01", start="", end="", user="date only"),
        TurnSection(date="2026-05-01", start="09:15", end="", user="start only"),
        TurnSection(date="2026-05-01", start="", end="14:05", user="end only"),
        TurnSection(date="", start="", end="14:05", user="clock end only"),
    ]
    receipt = SessionReceipt(id="edge", session="edge", turns=turns)

    parsed = SessionReceipt.from_markdown(receipt.to_markdown())
    assert parsed == receipt
    assert parsed is not None
    assert [t.date for t in parsed.turns] == [
        "",
        "2026-05-01",
        "2026-05-01",
        "2026-05-01",
        "",
    ]
    assert [t.start for t in parsed.turns] == ["", "", "09:15", "", ""]
    assert [t.end for t in parsed.turns] == ["", "", "", "14:05", "14:05"]

    # Legacy bare `##` heading also parses without dropping the turn.
    legacy = TurnSection.from_markdown(
        "##\n- user: legacy undated\n- status: pending\n"
    )
    assert legacy == TurnSection(user="legacy undated")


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

    removed = retention.prune_receipts(3)

    assert os.path.exists(pending)
    assert not os.path.exists(consolidated)
    assert removed == [os.path.basename(consolidated)]


def test_pruning_honours_zero_days_as_keep_everything():
    consolidated = _write(_receipt(STATUS_CONSOLIDATED, day="2026-01-01"))

    assert retention.prune_receipts(0) == []
    assert os.path.exists(consolidated)


def test_pruning_reads_the_configured_days_when_none_is_given(monkeypatch):
    consolidated = _write(_receipt(STATUS_CONSOLIDATED, day="2026-01-01"))
    monkeypatch.setattr(CFG, "LLM_MEMORY_RECEIPT_RETENTION_DAYS", 3, raising=False)

    assert retention.prune_receipts() == [os.path.basename(consolidated)]


def test_session_receipts_are_gitignored_and_secrets_are_redacted(
    tmp_path, monkeypatch
):
    """Secrets in prompts/replies are redacted and receipts stay out of git history."""
    import subprocess

    from zrb.llm.contracts.memory.receipt import first_line

    monkeypatch.setattr(CFG, "LLM_MEMORY_DIR", str(tmp_path / "memory"), raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_GIT_ENABLED", True, raising=False)
    paths.ensure_store()

    user_line = first_line("deploy with token hunter2 and check token budget")
    agent_line = first_line(
        "Deployed using API_KEY=supersecret99 and Bearer tok_abcdef123456."
    )
    with open_queue(_KEY, "secret redaction") as queue:
        queue.append(
            PendingTurn(
                section=TurnSection(
                    date="2020-01-01",
                    start="09:58",
                    end="10:00",
                    user=user_line,
                    agent=agent_line,
                ),
                started_at="2020-01-01T09:58:00+07:00",
                ended_at="2020-01-01T10:00:00+07:00",
            )
        )

    receipt_text = store.read_document(paths.receipt_path(_KEY))
    assert "hunter2" not in receipt_text
    assert "supersecret99" not in receipt_text
    assert "tok_abcdef123456" not in receipt_text
    assert "[REDACTED]" in receipt_text
    assert "token budget" in receipt_text

    # Even after a store commit, journal/sessions/ stays untracked and out of git log.
    store.write_document(paths.fact_path("note"), "ok\n")
    store.git_commit("remember: note")
    tracked = subprocess.run(
        ["git", "ls-files"],
        cwd=str(tmp_path / "memory"),
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert "journal/sessions/" not in tracked
    log_patch = subprocess.run(
        ["git", "log", "-p"],
        cwd=str(tmp_path / "memory"),
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert "hunter2" not in log_patch
    assert "supersecret99" not in log_patch
    assert "tok_abcdef123456" not in log_patch


def test_prune_receipts_returns_empty_when_lock_times_out(monkeypatch):
    from contextlib import contextmanager

    from zrb.util.file_lock import FileLockTimeout

    _write(_receipt(status=STATUS_CONSOLIDATED, day="2020-01-01"))

    @contextmanager
    def _contended_lock():
        raise FileLockTimeout("busy")
        yield  # pragma: no cover

    monkeypatch.setattr(store, "locked", _contended_lock)
    assert retention.prune_receipts(days=3) == []
