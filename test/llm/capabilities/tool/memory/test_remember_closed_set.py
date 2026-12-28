"""A counted claim reaches the store through `remember`, and a diary refuses one."""

import pytest

from zrb.config.config import CFG
from zrb.llm.capabilities.tool.memory import remember
from zrb.llm.contracts.memory import store
from zrb.llm.contracts.memory.render import core_line


@pytest.fixture
def store_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(CFG, "LLM_MEMORY_DIR", str(tmp_path / "memory"), raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_CORE_MAX_CHARS", 4_000, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_GIT_ENABLED", False, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_LOCK_TIMEOUT", 5.0, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_LOG_RETENTION_DAYS", 90, raising=False)
    return tmp_path / "memory"


_NAMES = ["alpha", "beta"]


def test_a_counted_claim_with_its_names_is_stored(store_dir):
    """The whole path, not the validator alone: the tool has to accept the fields."""
    message = remember(
        "special-dirs",
        "Two directories are special",
        cues=_NAMES,
        closed_set=True,
        pin=True,
    )
    assert "Remembered special-dirs" in message
    fact = store.load_fact("special-dirs")
    assert fact is not None
    assert fact.cues == ("alpha", "beta")
    assert fact.closed_set is True
    line = core_line(fact) or ""
    assert "exact set [2]: alpha, beta" in line


def test_a_counted_claim_without_its_names_is_refused_by_the_tool(store_dir):
    message = remember("special-dirs", "Two directories are special")
    assert "names" in message
    assert store.load_fact("special-dirs") is None


def test_a_counted_claim_with_names_but_no_closed_set_is_refused(store_dir):
    """The names are stored and the block would not show them: a count nobody can act on."""
    message = remember("special-dirs", "Two directories are special", cues=_NAMES)
    assert "closed_set" in message
    assert store.load_fact("special-dirs") is None


def test_a_revision_keeps_the_names_the_file_already_has(store_dir):
    """The check runs on the merged fact: a shorter claim inherits its names."""
    remember(
        "special-dirs", "Two directories are special", cues=_NAMES, closed_set=True
    )
    remember("special-dirs", "Two directories are special, and both are mine")
    fact = store.load_fact("special-dirs")
    assert fact is not None
    assert fact.cues == ("alpha", "beta")
    assert fact.closed_set is True


def test_a_diary_refuses_the_names_of_a_fact(store_dir):
    message = remember(
        "2026-12-01", "A day", kind="diary", cues=["alpha"], closed_set=True
    )
    assert "has no list of names" in message
    assert store.load_diary("2026-12-01") is None


def test_a_revision_that_changes_the_count_is_judged_as_the_file_becomes(store_dir):
    """Stored names meet a claim that now counts more: the file would contradict itself."""
    remember(
        "special-dirs", "Two directories are special", cues=_NAMES, closed_set=True
    )
    message = remember("special-dirs", "Three directories are special")
    assert "3" in message
    assert "2" in message
    fact = store.load_fact("special-dirs")
    assert fact is not None
    assert fact.claim == "Two directories are special"
