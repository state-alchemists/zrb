"""Backups stay inside the history tree, never impersonate a conversation, and
never publish each other's bytes.

Three defects shared one cause: a backup was just another `<name>-<timestamp>.json`
beside the live transcript. A client-supplied conversation name could therefore
put one outside `LLM_HISTORY_DIR`; a real conversation whose name ends in a
timestamp looked like a backup of another one and was deleted by rotation; and
two saves of the same conversation shared one predictable `.tmp` inode.
"""

import json
import os
import shutil
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from pydantic_ai.messages import ModelRequest, UserPromptPart

import zrb.llm.capabilities.history_manager.file_history_manager.manager as manager_module
import zrb.llm.capabilities.history_manager.file_history_manager.storage as storage_module
from zrb.config.config import CFG
from zrb.llm.capabilities.history_manager.file_history_manager import FileHistoryManager


def _save(manager: FileHistoryManager, name: str) -> None:
    manager.update(name, [ModelRequest(parts=[UserPromptPart(content="hi")])])
    manager.save(name)


def test_a_traversing_conversation_name_cannot_write_a_backup_outside_history(
    tmp_path,
):
    """`../escaped` is sanitized into one segment for the live file, and the
    backup path must be sanitized and contained the same way."""
    history_dir = tmp_path / "history"
    manager = FileHistoryManager(str(history_dir))

    _save(manager, "../escaped")

    assert (history_dir / "..escaped.json").exists()
    assert not list(tmp_path.glob("escaped*.json"))
    assert [path for path in tmp_path.iterdir() if path.suffix == ".json"] == []

    backups = [path for path in (history_dir / "backups").rglob("*.json")]
    assert backups, "expected the backup to land inside the history directory"
    assert all(path.is_relative_to(history_dir / "backups") for path in backups)


def test_rotation_never_deletes_timestamp_named_live_conversations(
    tmp_path, monkeypatch
):
    """A conversation named `standup-2026-11-20-09-00` is not a backup of
    `standup`. With one backup retained, the old rotation deleted the other two
    live conversations on the last save."""
    monkeypatch.setattr(CFG, "LLM_HISTORY_BACKUP_RETAIN", 1, raising=False)
    manager = FileHistoryManager(str(tmp_path))
    names = [
        "standup-2026-11-20-09-00",
        "standup-2026-11-20-10-00",
        "standup-2026-11-20-11-00",
    ]

    for index, name in enumerate(names):
        manager.update(
            name, [ModelRequest(parts=[UserPromptPart(content=f"hi {index}")])]
        )
        manager.save(name)
        for live_name in names[: index + 1]:
            assert (
                tmp_path / f"{live_name}.json"
            ).exists(), f"live conversation {live_name} deleted by the save of {name}"

    assert set(os.listdir(tmp_path / "backups")) == set(names)
    assert set(names) <= set(manager.search(""))


def test_concurrent_saves_publish_one_complete_transcript(tmp_path, monkeypatch):
    """Two saves of one conversation never share a temporary inode.

    The writes are forced to overlap: the first starts its JSON, waits for the
    second to publish, then finishes. With a predictable `<file>.tmp` both
    saves open the same inode, the second renames it over the live file and the
    first finishes writing into the published file, leaving invalid JSON while
    one of the two saves reports failure. With `mkstemp` each save owns its
    temporary file and the last complete write wins.
    """
    history_dir = str(tmp_path)
    first = FileHistoryManager(history_dir)
    second = FileHistoryManager(history_dir)
    first.update("shared", [ModelRequest(parts=[UserPromptPart(content="first")])])
    second.update("shared", [ModelRequest(parts=[UserPromptPart(content="second")])])

    first_started = threading.Event()
    second_written = threading.Event()

    def coordinated_dump(data, stream, **kwargs):
        if data[0]["parts"][0]["content"] == "first":
            stream.write('{"writer": "first"')
            stream.flush()
            first_started.set()
            if not second_written.wait(timeout=5):
                raise RuntimeError("the second save never wrote")
            stream.write("}")
        else:
            if not first_started.wait(timeout=5):
                raise RuntimeError("the first save never started")
            stream.write('{"writer": "second"}')
            stream.flush()
            second_written.set()

    monkeypatch.setattr(storage_module.json, "dump", coordinated_dump)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(first.save, "shared", False),
            pool.submit(second.save, "shared", False),
        ]
        for future in futures:
            future.result(timeout=10)

    with open(os.path.join(history_dir, "shared.json"), encoding="utf-8") as stream:
        assert json.load(stream) in ({"writer": "first"}, {"writer": "second"})
    assert not first.is_dirty("shared")
    assert not second.is_dirty("shared")
    assert not [name for name in os.listdir(history_dir) if name.endswith(".tmp")]


@pytest.mark.parametrize("name", [".", ".."])
def test_a_dot_segment_name_gets_no_backup(tmp_path, name):
    """`.json` appended to `.`/`..` is a harmless filename, but either one as a
    directory name would escape `backups/`, so no backup is written."""
    manager = FileHistoryManager(str(tmp_path))

    _save(manager, name)

    assert not (tmp_path / "backups").exists()


@pytest.mark.skipif(os.name != "posix", reason="symlinks need POSIX semantics")
def test_a_symlinked_backup_directory_is_refused(tmp_path):
    """The sanitized key is checked after resolving symlinks, so a link in
    `backups/` cannot redirect the write outside the history directory."""
    history_dir = tmp_path / "history"
    (history_dir / "backups").mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    os.symlink(str(outside), str(history_dir / "backups" / "hello"))

    manager = FileHistoryManager(str(history_dir))
    _save(manager, "hello")

    assert (history_dir / "hello.json").exists()
    assert os.listdir(outside) == []


def test_a_failed_replace_cleans_up_its_temporary_file(tmp_path, monkeypatch):
    """`mkstemp` leaves its file behind if the rename fails; the save removes
    it, keeps the entry dirty and reports failure."""
    manager = FileHistoryManager(str(tmp_path))
    manager.update("hello", [ModelRequest(parts=[UserPromptPart(content="hi")])])

    def fail_replace(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(storage_module.os, "replace", fail_replace)

    manager.save("hello", write_backup=False)

    assert manager.is_dirty("hello")
    assert not (tmp_path / "hello.json").exists()
    assert not [name for name in os.listdir(tmp_path) if name.endswith(".tmp")]


def test_a_symlinked_backups_root_cannot_receive_the_backup(tmp_path, monkeypatch):
    """`backups/` itself can be a symlink; the resolved root must stay inside.

    Resolving the per-conversation directory against a symlinked `backups/`
    made the external target its own trusted root, so the backup path was
    accepted and only the writer's own symlink rejection stopped it — reported
    as a failed save. The root is refused up front now: the live transcript
    still saves, the backup is never attempted, and no write failure is
    reported.
    """
    reported: list[str] = []
    record_print = lambda *values, **kwargs: reported.append(
        " ".join(str(value) for value in values)
    )
    monkeypatch.setattr(
        "zrb.llm.capabilities.history_manager.file_history_manager.storage.zrb_print",
        record_print,
    )
    monkeypatch.setattr(
        "zrb.llm.capabilities.history_manager.file_history_manager.backup.zrb_print",
        record_print,
    )
    history_dir = tmp_path / "history"
    history_dir.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    os.symlink(str(outside), str(history_dir / "backups"))

    _save(FileHistoryManager(str(history_dir)), "hello")

    assert (history_dir / "hello.json").exists()
    assert list(outside.rglob("*.json")) == []
    assert not any("Failed to save history" in line for line in reported)
    assert any("backup root" in line for line in reported)


def test_a_symlinked_backups_root_is_never_swept_by_retention(tmp_path, monkeypatch):
    """The retention sweep reads `backups/` too, so an escaping root must not
    let it remove a directory outside the history tree."""
    monkeypatch.setattr(CFG, "LLM_HISTORY_RETENTION", "1d", raising=False)
    monkeypatch.setattr(CFG, "LLM_HISTORY_BACKUP_RETAIN", 0, raising=False)
    history_dir = tmp_path / "history"
    history_dir.mkdir()
    outside = tmp_path / "outside"
    stale = outside / "bold-arch-1234"
    stale.mkdir(parents=True)
    backup_file = stale / "2024-01-01-10-00-00.json"
    backup_file.write_text("[]")
    stamp = time.time() - 3 * 86400
    os.utime(backup_file, (stamp, stamp))
    os.utime(stale, (stamp, stamp))
    os.symlink(str(outside), str(history_dir / "backups"))

    _save(FileHistoryManager(str(history_dir)), "warm-base-0001")

    assert os.path.exists(stale)


@pytest.mark.skipif(os.name != "posix", reason="symlinks need POSIX semantics")
def test_a_conversation_directory_symlinked_after_a_save_is_refused(tmp_path):
    """The descriptor writer opens `backups/<name>` with `O_NOFOLLOW`.

    A link planted at the conversation directory after the first save cannot
    receive the next backup: the second save refuses it and nothing is written
    outside the history tree.
    """
    history_dir = tmp_path / "history"
    manager = FileHistoryManager(str(history_dir))
    _save(manager, "hello")
    outside = tmp_path / "outside"
    outside.mkdir()
    shutil.rmtree(history_dir / "backups" / "hello")
    os.symlink(str(outside), str(history_dir / "backups" / "hello"))

    _save(manager, "hello")

    assert os.listdir(outside) == []
    assert (history_dir / "backups" / "hello").is_symlink()


@pytest.mark.skipif(os.name != "posix", reason="symlinks need POSIX semantics")
def test_a_directory_swapped_during_the_save_cannot_receive_the_backup(
    tmp_path, monkeypatch
):
    """A link planted between the directory check and the temp file is followed
    by a pathname write and refused by the descriptor writer.

    The hook fires when a temporary file is about to be created through
    `backups/hello` — the window a path-based write leaves open. The descriptor
    writer never creates one through a pathname, so the backup lands inside the
    tree and nothing appears outside.
    """
    history_dir = tmp_path / "history"
    (history_dir / "backups" / "hello").mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    real_mkstemp = tempfile.mkstemp
    swapped = False

    def swapping_mkstemp(*args, **kwargs):
        nonlocal swapped
        directory = kwargs.get("dir")
        if (
            not swapped
            and directory is not None
            and str(directory).endswith(os.path.join("backups", "hello"))
        ):
            swapped = True
            shutil.rmtree(directory)
            os.symlink(str(outside), str(directory))
        return real_mkstemp(*args, **kwargs)

    monkeypatch.setattr(tempfile, "mkstemp", swapping_mkstemp)
    _save(FileHistoryManager(str(history_dir)), "hello")

    assert os.listdir(outside) == []
    assert not swapped
    assert list((history_dir / "backups" / "hello").glob("*.json"))


def test_two_backups_in_the_same_second_are_both_kept(tmp_path):
    """Two saves with the same clock second must not publish one backup name."""
    from datetime import datetime as real_datetime
    from unittest.mock import patch

    history_dir = str(tmp_path)
    first = FileHistoryManager(history_dir)
    second = FileHistoryManager(history_dir)
    first.update("same-second", [ModelRequest(parts=[UserPromptPart(content="first")])])
    second.update(
        "same-second", [ModelRequest(parts=[UserPromptPart(content="second")])]
    )
    fixed = real_datetime(2026, 1, 1, 10, 0, 0)

    class FixedDatetime(real_datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed

    with patch.object(manager_module, "datetime", FixedDatetime):
        first.save("same-second")
        second.save("same-second")

    backups = sorted((tmp_path / "backups" / "same-second").glob("*.json"))
    assert len(backups) == 2
    assert backups[0].name != backups[1].name


def test_windows_transient_replace_permission_error_is_retried(tmp_path, monkeypatch):
    """Concurrent `os.replace` calls on Windows can hit transient `WinError 5`
    access-denied errors; retrying succeeds and clears the dirty flag."""
    manager = FileHistoryManager(str(tmp_path))
    manager.update("shared", [ModelRequest(parts=[UserPromptPart(content="hi")])])

    real_replace = os.replace
    attempts = 0

    def flaky_replace(src, dst):
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise PermissionError("Access is denied")
        return real_replace(src, dst)

    monkeypatch.setattr(storage_module.os, "name", "nt")
    monkeypatch.setattr(storage_module.os, "replace", flaky_replace)
    monkeypatch.setattr(storage_module.time, "sleep", lambda _: None)

    manager.save("shared", write_backup=False)

    assert attempts == 3
    assert not manager.is_dirty("shared")
    assert (tmp_path / "shared.json").exists()
    assert not [name for name in os.listdir(tmp_path) if name.endswith(".tmp")]


def test_windows_persistent_replace_permission_error_fails_and_cleans_tmp(
    tmp_path, monkeypatch
):
    """A persistent `PermissionError` still fails after retries and removes its
    temporary file rather than looping forever."""
    manager = FileHistoryManager(str(tmp_path))
    manager.update("locked", [ModelRequest(parts=[UserPromptPart(content="hi")])])

    def always_denied(src, dst):
        raise PermissionError("Access is denied")

    monkeypatch.setattr(storage_module.os, "name", "nt")
    monkeypatch.setattr(storage_module.os, "replace", always_denied)
    monkeypatch.setattr(storage_module.time, "sleep", lambda _: None)

    manager.save("locked", write_backup=False)

    assert manager.is_dirty("locked")
    assert not (tmp_path / "locked.json").exists()
    assert not [name for name in os.listdir(tmp_path) if name.endswith(".tmp")]


def test_concurrent_update_during_save_keeps_conversation_dirty(tmp_path, monkeypatch):
    """A newer update() landing while save() is writing must not have its dirty
    flag cleared by the older save finishing."""
    manager = FileHistoryManager(str(tmp_path))
    v1 = [ModelRequest(parts=[UserPromptPart(content="v1")])]
    v2 = [ModelRequest(parts=[UserPromptPart(content="v2")])]
    manager.update("race", v1)

    writing = threading.Event()
    updated = threading.Event()
    real_dump = storage_module.json.dump

    def slow_dump(data, stream, **kwargs):
        writing.set()
        assert updated.wait(timeout=5)
        return real_dump(data, stream, **kwargs)

    monkeypatch.setattr(storage_module.json, "dump", slow_dump)

    def updater():
        assert writing.wait(timeout=5)
        manager.update("race", v2)
        updated.set()

    thread = threading.Thread(target=updater)
    thread.start()
    manager.save("race", write_backup=False)
    thread.join(timeout=5)

    assert manager.is_dirty("race")
    assert manager.load("race") is v2


def test_concurrent_saves_never_leave_an_older_snapshot_on_disk(tmp_path, monkeypatch):
    """A save of the newer snapshot must not be overtaken by a slower save of
    the older one: saves of one conversation are serialized."""
    manager = FileHistoryManager(str(tmp_path))
    v1 = [ModelRequest(parts=[UserPromptPart(content="v1")])]
    v2 = [ModelRequest(parts=[UserPromptPart(content="v2")])]
    manager.update("race", v1)

    first_writing = threading.Event()
    release_first = threading.Event()
    calls = 0
    real_dump = storage_module.json.dump

    def slow_first_dump(data, stream, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            first_writing.set()
            assert release_first.wait(timeout=5)
        return real_dump(data, stream, **kwargs)

    monkeypatch.setattr(storage_module.json, "dump", slow_first_dump)

    first = threading.Thread(target=manager.save, args=("race", False))
    first.start()
    assert first_writing.wait(timeout=5)
    manager.update("race", v2)
    second = threading.Thread(target=manager.save, args=("race", False))
    second.start()
    time.sleep(0.2)  # let the second save reach the first one's lock (or race past it)
    release_first.set()
    first.join(timeout=5)
    second.join(timeout=5)

    on_disk = FileHistoryManager(str(tmp_path)).load("race")
    assert on_disk[0].parts[0].content == "v2"
    assert not manager.is_dirty("race")


def test_prune_receives_immutable_frozenset_snapshot(tmp_path, monkeypatch):
    """Retention pruning receives an immutable frozenset of dirty names so
    concurrent updates cannot mutate the set during iteration."""
    seen: list[object] = []

    def fake_prune(history_dir, current, dirty):
        seen.append(dirty)

    monkeypatch.setattr(manager_module, "prune_expired_histories", fake_prune)
    manager = FileHistoryManager(str(tmp_path))
    manager.update("other", [ModelRequest(parts=[UserPromptPart(content="o")])])
    manager.update("curr", [ModelRequest(parts=[UserPromptPart(content="c")])])
    manager.save("curr", write_backup=False)

    assert len(seen) == 1
    assert isinstance(seen[0], frozenset)
    assert "other" in seen[0]


def _write_backup_within(seconds, *args):
    """Run write_conversation_backup in a thread so a spin cannot hang the suite."""
    from zrb.llm.capabilities.history_manager.file_history_manager.backup import (
        write_conversation_backup,
    )

    result: list[object] = []
    thread = threading.Thread(
        target=lambda: result.append(write_conversation_backup(*args)), daemon=True
    )
    thread.start()
    thread.join(timeout=seconds)
    assert not thread.is_alive(), "backup publishing never finished"
    return result[0]


@pytest.mark.skipif(
    os.name != "posix" or not hasattr(os, "O_DIRECTORY"),
    reason="descriptor-based backup writer is POSIX only",
)
def test_backups_past_the_counter_range_in_one_second_still_get_unique_names(tmp_path):
    from datetime import datetime

    ts = datetime(2026, 1, 1, 10, 0, 0, 123456)
    directory = tmp_path / "backups" / "busy"
    directory.mkdir(parents=True, mode=0o700)
    stem = "2026-01-01-10-00-00"
    taken = [f"{stem}.json", *(f"{stem}-{n}.json" for n in range(1, 1001))]
    for name in taken:
        (directory / name).write_text("{}")

    names = [_write_backup_within(10, str(tmp_path), "busy", ts, {}) for _ in range(3)]

    assert None not in names
    assert len(set(names)) == 3
    assert len(os.listdir(directory)) == len(taken) + 3


@pytest.mark.skipif(
    os.name != "posix" or not hasattr(os, "O_DIRECTORY"),
    reason="descriptor-based backup writer is POSIX only",
)
def test_a_backup_that_can_never_be_published_gives_up_and_cleans_up(
    tmp_path, monkeypatch
):
    from datetime import datetime

    from zrb.llm.capabilities.history_manager.file_history_manager import backup

    def always_exists(*args, **kwargs):
        raise FileExistsError("collision")

    monkeypatch.setattr(backup.os, "link", always_exists)

    result = _write_backup_within(
        10, str(tmp_path), "stuck", datetime(2026, 1, 1, 10, 0, 0), {}
    )

    assert result is None
    assert os.listdir(tmp_path / "backups" / "stuck") == []
