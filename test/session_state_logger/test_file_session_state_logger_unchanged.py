"""An unchanged snapshot is not written again.

A chat session writes its state every 100 ms for as long as it is open, and an
idle one produces the same snapshot each time: 49 file swaps in five seconds of
doing nothing. The file is rewritten when the snapshot differs, or is gone.
"""

import os
from unittest.mock import patch

import pytest

from zrb.session_state_log.session_state_log import SessionStateLog
from zrb.session_state_logger.file_session_state_logger import (
    HEARTBEAT_SECONDS,
    REMEMBERED_SESSIONS,
    FileSessionStateLogger,
)


def _log(**changes) -> SessionStateLog:
    fields = dict(
        name="idle",
        start_time="2024-01-15 10:30:00.123456",
        main_task_name="chat",
        path=["chat"],
        input={},
        final_result="",
        finished=False,
        log=[],
        task_status={},
    )
    fields.update(changes)
    return SessionStateLog(**fields)


@pytest.fixture
def swaps():
    """Every `os.replace` the logger performs — one per file written."""
    real_replace = os.replace
    calls = []

    def counting(source, destination):
        calls.append(destination)
        real_replace(source, destination)

    with patch("os.replace", side_effect=counting):
        yield calls


def test_an_identical_snapshot_is_not_written_again(tmp_path, swaps):
    logger = FileSessionStateLogger(str(tmp_path))
    for _ in range(50):
        logger.write(_log())
    assert len(swaps) == 1


def test_a_changed_snapshot_is_written(tmp_path, swaps):
    logger = FileSessionStateLogger(str(tmp_path))
    logger.write(_log())
    logger.write(_log(final_result="done", finished=True))
    assert len(swaps) == 2
    assert '"final_result":"done"' in (tmp_path / "idle.json").read_text()


def test_a_deleted_file_is_written_back(tmp_path, swaps):
    """Pruning, or a person tidying the directory, must not leave a live session unlogged."""
    logger = FileSessionStateLogger(str(tmp_path))
    logger.write(_log())
    (tmp_path / "idle.json").unlink()
    logger.write(_log())
    assert (tmp_path / "idle.json").exists()
    assert len(swaps) == 2


def test_the_timeline_entry_is_made_once(tmp_path):
    logger = FileSessionStateLogger(str(tmp_path))
    with patch(
        "zrb.session_state_logger.file_session_state_logger.write_file"
    ) as write_file:
        write_file.side_effect = lambda path, content: (
            os.makedirs(os.path.dirname(path), exist_ok=True),
            open(path, "w").close(),
        )
        for _ in range(10):
            logger.write(_log())
    assert write_file.call_count == 1


def test_the_timeline_entry_waits_for_a_start_time(tmp_path):
    """No start time, no timeline path: the entry is made when one appears."""
    logger = FileSessionStateLogger(str(tmp_path))
    logger.write(_log(start_time=""))
    assert not (tmp_path / "_timeline").exists()
    logger.write(_log())
    assert list((tmp_path / "_timeline").rglob("idle"))


def test_a_missing_timeline_entry_is_made_again(tmp_path):
    logger = FileSessionStateLogger(str(tmp_path))
    logger.write(_log())
    (entry,) = (tmp_path / "_timeline").rglob("idle")
    entry.unlink()
    logger.write(_log())
    assert entry.exists()


def _age(path, seconds):
    """Make *path* look *seconds* old."""
    then = os.path.getmtime(path) - seconds
    os.utime(path, (then, then))


def test_an_idle_session_keeps_its_file_fresh_for_retention(tmp_path, swaps):
    """Pruning reads the file's mtime, so an unchanged snapshot is touched now
    and then, without being rewritten."""
    logger = FileSessionStateLogger(str(tmp_path))
    path = tmp_path / "idle.json"
    with patch("time.monotonic", return_value=1000.0):
        logger.write(_log())
    _age(path, 3600)
    stale = path.stat().st_mtime

    with patch("time.monotonic", return_value=1000.0 + HEARTBEAT_SECONDS - 1):
        logger.write(_log())
    assert path.stat().st_mtime == stale

    with patch("time.monotonic", return_value=1000.0 + HEARTBEAT_SECONDS):
        logger.write(_log())
    assert path.stat().st_mtime > stale
    assert len(swaps) == 1


def test_an_idle_session_is_not_pruned_as_expired(tmp_path):
    logger = FileSessionStateLogger(str(tmp_path))
    with patch("time.monotonic", return_value=1000.0):
        logger.write(_log())
    _age(tmp_path / "idle.json", 3600)
    with patch("time.monotonic", return_value=1000.0 + HEARTBEAT_SECONDS):
        logger.write(_log())

    fresh = FileSessionStateLogger(
        str(tmp_path), retention_seconds=600, prune_interval_seconds=0
    )
    fresh.write(_log(name="other"))
    assert (tmp_path / "idle.json").exists()


def test_the_logger_forgets_the_oldest_sessions_and_writes_them_again(tmp_path, swaps):
    """Memory is bounded: past `REMEMBERED_SESSIONS` the oldest is forgotten,
    so its next snapshot is written even though nothing changed."""
    logger = FileSessionStateLogger(str(tmp_path))
    for number in range(REMEMBERED_SESSIONS + 1):
        logger.write(_log(name=f"session-{number}"))
    assert len(swaps) == REMEMBERED_SESSIONS + 1

    logger.write(_log(name=f"session-{REMEMBERED_SESSIONS}"))
    assert len(swaps) == REMEMBERED_SESSIONS + 1  # still remembered

    logger.write(_log(name="session-0"))
    assert len(swaps) == REMEMBERED_SESSIONS + 2  # forgotten, so rewritten


def test_a_session_nobody_touches_is_pruned_as_expired(tmp_path):
    """The control for the test above: the same pruning does remove a stale file."""
    FileSessionStateLogger(str(tmp_path)).write(_log())
    _age(tmp_path / "idle.json", 3600)
    FileSessionStateLogger(
        str(tmp_path), retention_seconds=600, prune_interval_seconds=0
    ).write(_log(name="other"))
    assert not (tmp_path / "idle.json").exists()


@pytest.mark.parametrize(
    "retention, expected",
    [(0, HEARTBEAT_SECONDS), (3600, HEARTBEAT_SECONDS), (30, 15), (1, 0.5)],
)
def test_the_heartbeat_is_never_longer_than_half_the_retention(
    tmp_path, retention, expected
):
    logger = FileSessionStateLogger(str(tmp_path), retention_seconds=retention)
    assert logger.heartbeat_seconds() == expected


def test_a_short_retention_is_refreshed_before_the_file_could_expire(tmp_path):
    """The case a fixed 60 s heartbeat got wrong: with 30 s of retention the
    file must be touched by the 15 s mark, not left to go stale and be pruned."""
    logger = FileSessionStateLogger(str(tmp_path), retention_seconds=30)
    path = tmp_path / "idle.json"
    with patch("time.monotonic", return_value=1000.0):
        logger.write(_log())
    _age(path, 3600)
    stale = path.stat().st_mtime

    with patch("time.monotonic", return_value=1000.0 + 14):
        logger.write(_log())
    assert path.stat().st_mtime == stale
    with patch("time.monotonic", return_value=1000.0 + 15):
        logger.write(_log())
    assert path.stat().st_mtime > stale


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_a_file_replaced_by_a_symlink_is_replaced_not_followed(tmp_path, swaps):
    """The unchanged-snapshot shortcut must not keep writing through whatever
    took the file's place; the atomic swap replaces the entry itself."""
    logger = FileSessionStateLogger(str(tmp_path))
    logger.write(_log())
    other = tmp_path / "elsewhere.json"
    other.write_text("not a session log")
    (tmp_path / "idle.json").unlink()
    (tmp_path / "idle.json").symlink_to(other)

    logger.write(_log())

    assert not (tmp_path / "idle.json").is_symlink()
    assert '"name":"idle"' in (tmp_path / "idle.json").read_text()
    assert other.read_text() == "not a session log"
    assert len(swaps) == 2
