"""A save never loses a newer update or overwrites newer bytes with older ones.

`update()` runs on the event loop while `save()` runs in a worker thread, and a
web chat has many conversations at once. These tests hold a save mid-write and
land an update in it.
"""

import threading
import time

from pydantic_ai.messages import ModelRequest, UserPromptPart

import zrb.llm.capabilities.history_manager.file_history_manager.manager as manager_module
import zrb.llm.capabilities.history_manager.file_history_manager.storage as storage_module
from zrb.llm.capabilities.history_manager.file_history_manager import FileHistoryManager


def _save(manager: FileHistoryManager, name: str) -> None:
    manager.update(name, [ModelRequest(parts=[UserPromptPart(content="hi")])])
    manager.save(name)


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
