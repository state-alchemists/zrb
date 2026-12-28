"""A second id is not a second belief: the refusal reaches the writer."""

import os

import pytest

from zrb.config.config import CFG
from zrb.llm.capabilities.tool.memory import forget, remember
from zrb.llm.contracts.memory import store


@pytest.fixture
def store_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(CFG, "LLM_MEMORY_DIR", str(tmp_path / "memory"), raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_CORE_MAX_CHARS", 4_000, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_GIT_ENABLED", False, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_LOCK_TIMEOUT", 5.0, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_LOG_RETENTION_DAYS", 90, raising=False)
    return tmp_path / "memory"


def test_a_second_id_saying_the_same_thing_names_the_first_and_writes_nothing(
    store_dir,
):
    remember("staging-ssh-port", "Staging SSH is port 2222.")
    message = remember("ssh-port", "Staging SSH is port 2222.")
    assert "`staging-ssh-port` already says this" in message
    assert "Nothing was written" in message
    assert store.load_fact("ssh-port") is None
    assert len(os.listdir(os.path.join(str(store_dir), "facts"))) == 1


def test_the_same_id_is_a_revision_and_is_never_a_duplicate(store_dir):
    """Re-using an id is how a claim is revised, including to the same sentence."""
    remember("staging-ssh-port", "Staging SSH is port 2222.")
    message = remember("staging-ssh-port", "Staging SSH is port 2222.")
    assert "Remembered staging-ssh-port" in message


def test_a_different_belief_under_a_second_id_is_written(store_dir):
    remember("staging-ssh-port", "Staging SSH is port 2222.")
    message = remember("staging-host", "Staging runs on the alpha box.")
    assert "Remembered staging-host" in message
    assert store.load_fact("staging-host") is not None


def test_reviving_a_retired_id_is_checked_against_the_active_store(store_dir):
    """A revival puts the belief back in the core, beside whatever else says it."""
    remember("a", "The deployment uses SSH port 2222.")
    remember("b", "The deployment uses a bastion host.")
    forget("a", "stale")
    assert "Remembered b" in remember("b", "The deployment uses SSH port 2222.")
    refusal = remember("a", "The deployment uses SSH port 2222.")
    assert "`b` already says this" in refusal
    revived = store.load_fact("a")
    assert revived is not None
    assert not revived.is_active


def test_a_retired_id_is_revived_when_nothing_else_says_it(store_dir):
    remember("a", "The deployment uses SSH port 2222.")
    forget("a", "stale")
    assert "Remembered a" in remember("a", "The deployment uses SSH port 2222.")
    revived = store.load_fact("a")
    assert revived is not None
    assert revived.is_active
