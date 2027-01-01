"""The parsed-fact cache: a turn loads the store several times, a note is parsed once."""

import os

import pytest

from zrb.config.config import CFG
from zrb.llm.contracts.memory import paths, store
from zrb.llm.contracts.memory.model import Fact


@pytest.fixture
def store_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(CFG, "LLM_MEMORY_DIR", str(tmp_path / "memory"), raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_GIT_ENABLED", False, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_LOCK_TIMEOUT", 5.0, raising=False)
    paths.ensure_store()
    return tmp_path / "memory"


def test_an_unchanged_fact_is_not_read_again(store_dir, monkeypatch):
    """A turn loads the store several times; only a changed note is re-read."""
    for fact_id in ("a", "b"):
        store.save_fact(Fact(id=fact_id, claim=f"{fact_id} is true."))
    store.load_facts()
    reads: list[str] = []
    real_read = store.read_document
    monkeypatch.setattr(
        store, "read_document", lambda path: reads.append(path) or real_read(path)
    )
    store.load_facts()
    assert reads == []
    store.save_fact(Fact(id="b", claim="b changed."))
    assert [fact.claim for fact in store.load_facts()] == ["a is true.", "b changed."]
    assert [os.path.basename(path) for path in reads] == ["b.md"]


def test_a_fact_edited_in_place_is_read_again(store_dir):
    """A hand edit keeps the inode; its size and time still mark it changed."""
    store.save_fact(Fact(id="a", claim="Old."))
    assert [fact.claim for fact in store.load_facts()] == ["Old."]
    path = paths.fact_path("a")
    with open(path, encoding="utf-8") as f:
        text = f.read()
    with open(path, "w", encoding="utf-8") as f:
        f.write(text.replace("Old.", "Newer claim."))
    assert [fact.claim for fact in store.load_facts()] == ["Newer claim."]


def test_a_removed_fact_leaves_the_loaded_store(store_dir):
    for fact_id in ("a", "b"):
        store.save_fact(Fact(id=fact_id, claim=f"{fact_id} is true."))
    assert len(store.load_facts()) == 2
    os.remove(paths.fact_path("a"))
    assert [fact.id for fact in store.load_facts()] == ["b"]


def test_a_loaded_fact_is_the_callers_own_copy(store_dir):
    """Editing what `load_facts` returned must not reach the next caller."""
    store.save_fact(Fact(id="a", claim="Kept."))
    store.load_facts()[0].claim = "Edited by a caller."
    assert [fact.claim for fact in store.load_facts()] == ["Kept."]


def test_another_store_directory_is_not_served_from_the_first(
    store_dir, tmp_path, monkeypatch
):
    store.save_fact(Fact(id="a", claim="First store."))
    store.load_facts()
    monkeypatch.setattr(CFG, "LLM_MEMORY_DIR", str(tmp_path / "other"), raising=False)
    paths.ensure_store()
    assert store.load_facts() == []


def test_bodyless_refresh_preserves_loaded_bodies_under_concurrency(store_dir):
    """Concurrent body/bodyless reads never race on meta cache or drop bodies."""
    import threading

    for idx in range(5):
        store.save_fact(
            Fact(
                id=f"fact-{idx}",
                claim=f"Claim {idx}.",
                body=f"Evidence body for fact {idx}.",
            )
        )

    # Warm cache with full bodies, then hammer with concurrent body/bodyless reads.
    initial = {f.id: f.body for f in store.load_facts(include_bodies=True)}
    assert initial["fact-0"] == "Evidence body for fact 0."

    errors: list[Exception] = []

    def reader(include_bodies: bool) -> None:
        try:
            for _ in range(15):
                loaded = store.load_facts(include_bodies=include_bodies)
                if include_bodies:
                    for fact in loaded:
                        assert fact.body == initial[fact.id]
        except Exception as exc:
            errors.append(exc)

    threads = [
        threading.Thread(target=reader, args=(idx % 2 == 0,)) for idx in range(6)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)

    assert errors == []
    after = {f.id: f.body for f in store.load_facts(include_bodies=True)}
    assert after == initial
