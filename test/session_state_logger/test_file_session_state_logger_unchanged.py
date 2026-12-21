"""An unchanged snapshot is not written again.

A chat session writes its state every 100 ms for as long as it is open, and an
idle one produces the same snapshot each time: 49 file swaps in five seconds of
doing nothing. The file is rewritten when the snapshot differs, or is gone.
"""

import os
from unittest.mock import patch

import pytest

from zrb.session_state_log.session_state_log import SessionStateLog
from zrb.session_state_logger.file_session_state_logger import FileSessionStateLogger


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
