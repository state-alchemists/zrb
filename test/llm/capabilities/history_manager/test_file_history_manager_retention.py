"Retention for FileHistoryManager: auto-named conversations past"

import os
import time
from unittest.mock import patch

import pytest
from pydantic_ai.messages import ModelRequest, UserPromptPart

from zrb.llm.capabilities.history_manager.file_history_manager import FileHistoryManager


@pytest.fixture
def history_dir(tmp_path):
    return tmp_path


def _write(history_dir, name: str, age_seconds: float = 0) -> str:
    path = os.path.join(history_dir, f"{name}.json")
    with open(path, "w") as f:
        f.write("[]")
    stamp = time.time() - age_seconds
    os.utime(path, (stamp, stamp))
    return path


def _save(manager: FileHistoryManager, name: str) -> None:
    manager.update(name, [ModelRequest(parts=[UserPromptPart(content="hi")])])
    manager.save(name, write_backup=False)


@pytest.fixture
def retention():
    with (
        patch(
            "zrb.llm.capabilities.history_manager.file_history_manager.retention.CFG"
        ) as cfg,
        patch(
            "zrb.llm.capabilities.history_manager.file_history_manager.manager.CFG", cfg
        ),
    ):
        cfg.LLM_HISTORY_RETENTION = "1d"
        cfg.LLM_HISTORY_BACKUP_RETAIN = 0
        yield cfg


def test_an_expired_auto_named_conversation_is_pruned_with_its_backups(
    history_dir, retention
):
    old = _write(history_dir, "bold-arch-1234", age_seconds=3 * 86400)
    old_backup = _write(
        history_dir, "bold-arch-1234-2024-01-01-10-00-00", age_seconds=3 * 86400
    )
    fresh = _write(history_dir, "calm-atom-5678", age_seconds=60)

    _save(FileHistoryManager(str(history_dir)), "warm-base-0001")

    assert not os.path.exists(old)
    assert not os.path.exists(old_backup)
    assert os.path.exists(fresh)


def test_an_expired_auto_named_conversation_takes_its_backup_directory(
    history_dir, retention
):
    """Pruning a conversation also collects the backup set it owns, so
    retention leaves no backups of a conversation that no longer exists."""
    old = _write(history_dir, "bold-arch-1234", age_seconds=3 * 86400)
    backup_dir = os.path.join(history_dir, "backups", "bold-arch-1234")
    os.makedirs(backup_dir)
    _write(backup_dir, "2024-01-01-10-00-00", age_seconds=3 * 86400)

    _save(FileHistoryManager(str(history_dir)), "warm-base-0001")

    assert not os.path.exists(old)
    assert not os.path.exists(backup_dir)


def _age_tree(path: str, age_seconds: float) -> None:
    """Backdate a directory tree, so a backup set reads as *age_seconds* old."""
    stamp = time.time() - age_seconds
    for root, _, files in os.walk(path):
        for name in files:
            os.utime(os.path.join(root, name), (stamp, stamp))
    os.utime(path, (stamp, stamp))


def _save_with_backup(manager: FileHistoryManager, name: str) -> None:
    manager.update(name, [ModelRequest(parts=[UserPromptPart(content="hi")])])
    manager.save(name)


def test_an_orphaned_auto_named_backup_set_is_pruned_only_when_stale(
    history_dir, retention
):
    """A transcript renamed or removed outside the manager orphans its backup set.

    Retention collects `backups/<name>/` by the same cutoff as its live file —
    the set's own newest backup decides the age — and keeps it while fresh. A
    user-named conversation is never pruned, so its backup set is not
    retention's to delete either.
    """
    retention.LLM_HISTORY_BACKUP_RETAIN = 1
    manager = FileHistoryManager(str(history_dir))
    for name in ("bold-arch-1234", "calm-atom-5678", "my-project"):
        _save_with_backup(manager, name)

    backups_dir = os.path.join(history_dir, "backups")
    stale_orphan = os.path.join(backups_dir, "bold-arch-1234")
    fresh_orphan = os.path.join(backups_dir, "calm-atom-5678")
    named_orphan = os.path.join(backups_dir, "my-project")

    # The live files disappear from under the manager: one renamed elsewhere,
    # the others removed.
    os.rename(
        os.path.join(history_dir, "bold-arch-1234.json"),
        os.path.join(history_dir, "bold-arch-1234-greetings.json"),
    )
    os.remove(os.path.join(history_dir, "calm-atom-5678.json"))
    os.remove(os.path.join(history_dir, "my-project.json"))

    _age_tree(stale_orphan, 3 * 86400)
    _age_tree(named_orphan, 3 * 86400)

    _save(FileHistoryManager(str(history_dir)), "warm-base-0001")

    assert not os.path.exists(stale_orphan)
    assert os.path.exists(fresh_orphan)
    assert os.path.exists(named_orphan)


def test_an_expired_topic_named_conversation_is_pruned_too(history_dir, retention):
    old = _write(history_dir, "bold-arch-1234-greetings", age_seconds=3 * 86400)
    old_backup = _write(
        history_dir,
        "bold-arch-1234-greetings-2024-01-01-10-00-00",
        age_seconds=3 * 86400,
    )

    _save(FileHistoryManager(str(history_dir)), "warm-base-0001")

    assert not os.path.exists(old)
    assert not os.path.exists(old_backup)


def test_a_named_conversation_is_kept_however_old(history_dir, retention):
    named = _write(history_dir, "my-project", age_seconds=365 * 86400)

    _save(FileHistoryManager(str(history_dir)), "warm-base-0001")

    assert os.path.exists(named)


def test_the_conversation_being_saved_is_never_pruned(history_dir, retention):
    _write(history_dir, "bold-arch-1234", age_seconds=3 * 86400)

    _save(FileHistoryManager(str(history_dir)), "bold-arch-1234")

    assert os.path.exists(os.path.join(history_dir, "bold-arch-1234.json"))


def test_pruning_runs_once_per_manager(history_dir, retention):
    manager = FileHistoryManager(str(history_dir))
    _save(manager, "warm-base-0001")
    old = _write(history_dir, "bold-arch-1234", age_seconds=3 * 86400)

    _save(manager, "warm-base-0001")

    assert os.path.exists(old)


def test_zero_retention_keeps_every_conversation(history_dir, retention):
    retention.LLM_HISTORY_RETENTION = "0"
    old = _write(history_dir, "bold-arch-1234", age_seconds=10**8)

    _save(FileHistoryManager(str(history_dir)), "warm-base-0001")

    assert os.path.exists(old)


def test_a_retention_that_cannot_be_read_is_reported_and_prunes_nothing(
    history_dir, retention
):
    """A typo in the setting must reach the user, not be read as the shorter
    duration its prefix happens to spell. Nothing is pruned, and the save that
    triggered the sweep still lands."""
    retention.LLM_HISTORY_RETENTION = "1month"
    retention.ENV_PREFIX = "ZRB"
    old = _write(history_dir, "bold-arch-1234", age_seconds=3 * 86400)

    with patch(
        "zrb.llm.capabilities.history_manager.file_history_manager.retention.zrb_print"
    ) as mock_print:
        _save(FileHistoryManager(str(history_dir)), "warm-base-0001")

    assert os.path.exists(old)
    printed = str(mock_print.call_args)
    assert "ZRB_LLM_HISTORY_RETENTION" in printed
    assert "1month" in printed


def test_a_rename_is_refused_when_the_unsaved_history_cannot_be_written(history_dir):
    manager = FileHistoryManager(str(history_dir))
    manager.update(
        "bold-arch-1234", [ModelRequest(parts=[UserPromptPart(content="hi")])]
    )

    with patch("os.open", side_effect=OSError("disk full")):
        with pytest.raises(OSError):
            manager.rename("bold-arch-1234", "bold-arch-1234-greetings")

    assert manager.is_dirty("bold-arch-1234")
    assert manager.load("bold-arch-1234")


def test_a_rename_never_overwrites_an_existing_conversation(history_dir):
    manager = FileHistoryManager(str(history_dir))
    _save(manager, "bold-arch-1234")
    taken = _write(history_dir, "bold-arch-1234-greetings")

    with pytest.raises(OSError):
        manager.rename("bold-arch-1234", "bold-arch-1234-greetings")

    assert os.path.exists(os.path.join(history_dir, "bold-arch-1234.json"))
    assert open(taken).read() == "[]"


def test_a_legacy_delegated_transcript_is_not_pruned_as_a_conversation(
    history_dir, retention
):
    legacy = _write(
        history_dir, "bold-arch-1234-sub-reviewer-abcd1234", age_seconds=3 * 86400
    )

    _save(FileHistoryManager(str(history_dir)), "warm-base-0001")

    assert os.path.exists(legacy)


def test_a_rename_without_saved_history_is_refused(history_dir):
    manager = FileHistoryManager(str(history_dir))

    with pytest.raises(OSError, match="no saved history"):
        manager.rename("bold-arch-1234", "bold-arch-1234-greetings")


def test_a_rename_that_cannot_remove_the_source_leaves_no_duplicate(history_dir):
    manager = FileHistoryManager(str(history_dir))
    _save(manager, "bold-arch-1234")

    with patch("os.unlink", side_effect=[OSError("busy"), None]):
        with pytest.raises(OSError, match="busy"):
            manager.rename("bold-arch-1234", "bold-arch-1234-greetings")

    assert os.path.exists(os.path.join(history_dir, "bold-arch-1234.json"))


def test_a_rename_onto_a_conversation_open_in_memory_is_refused(history_dir):
    manager = FileHistoryManager(str(history_dir))
    _save(manager, "bold-arch-1234")
    manager.update(
        "bold-arch-1234-greetings", [ModelRequest(parts=[UserPromptPart(content="b")])]
    )

    with pytest.raises(OSError, match="open in memory"):
        manager.rename("bold-arch-1234", "bold-arch-1234-greetings")

    assert os.path.exists(os.path.join(history_dir, "bold-arch-1234.json"))


def test_a_rename_that_cannot_undo_its_link_names_both_files(history_dir):
    manager = FileHistoryManager(str(history_dir))
    _save(manager, "bold-arch-1234")

    with patch("os.unlink", side_effect=OSError("busy")):
        with pytest.raises(OSError, match="left both"):
            manager.rename("bold-arch-1234", "bold-arch-1234-greetings")
