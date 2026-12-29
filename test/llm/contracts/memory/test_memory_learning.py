"""A learning: a fact earned by meeting the same pattern again.

The encounters that earned it are the claim's evidence, so they are stored with
it as one line — "seen a few times" is a claim nobody can check, and three
session ids are one a later session can open.
"""

import pytest

from zrb.config.config import CFG
from zrb.llm.capabilities.tool.memory import remember
from zrb.llm.contracts.memory import store
from zrb.llm.contracts.memory.model import (
    KIND_LEARNING,
    MAX_EVIDENCE_CHARS,
    Fact,
    evidence_error,
)
from zrb.llm.contracts.memory.render import core_line, render_core


@pytest.fixture
def store_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(CFG, "LLM_MEMORY_DIR", str(tmp_path / "memory"), raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_CORE_MAX_CHARS", 4_000, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_GIT_ENABLED", False, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_LOCK_TIMEOUT", 5.0, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_LOG_RETENTION_DAYS", 90, raising=False)
    return tmp_path / "memory"


def test_a_learning_keeps_the_sessions_that_earned_it():
    """`evidence` is part of the claim, so it survives the file it is written in."""
    fact = Fact(
        id="run-black-first",
        claim="Run black before pytest: a requoted literal fails the test run.",
        kind=KIND_LEARNING,
        evidence="a1b2c3, c3d4e5 - failed twice without it",
        updated="2026-12-29T09:00:00",
    )

    restored = Fact.from_markdown(fact.to_markdown())

    assert restored is not None
    assert restored.kind == KIND_LEARNING
    assert restored.evidence == "a1b2c3, c3d4e5 - failed twice without it"


def test_a_learning_is_read_back_as_one():
    """The kind is in `KINDS`: a reader that met the file must not demote it."""
    fact = Fact(id="x", claim="X.", kind=KIND_LEARNING, evidence="two sessions")

    restored = Fact.from_markdown(fact.to_markdown())

    assert restored is not None
    assert restored.kind == KIND_LEARNING


def test_only_a_pinned_learning_reaches_the_block():
    """A learning acts at cue time, so only the one asked to be resident is."""
    pinned = Fact(id="pinned-learning", claim="X.", kind=KIND_LEARNING, pin=True)
    quiet = Fact(id="quiet-learning", claim="Y.", kind=KIND_LEARNING)

    block = render_core([pinned, quiet])

    assert "pinned-learning" in block
    assert "quiet-learning" not in block
    assert core_line(quiet) is None
    assert core_line(pinned) is not None


def test_evidence_is_one_line():
    """It is written as one frontmatter line and read back that way."""
    assert evidence_error(None) is None
    assert evidence_error("") is None
    assert "one line" in (evidence_error("a1b2c3\nthe rest of the story") or "")


def test_evidence_is_bounded():
    assert evidence_error("x" * MAX_EVIDENCE_CHARS) is None
    over = evidence_error("x" * (MAX_EVIDENCE_CHARS + 1))
    assert over is not None and str(MAX_EVIDENCE_CHARS) in over


def test_a_learning_is_written_with_its_evidence(store_dir):
    message = remember(
        "run-black-first",
        "Run black before pytest: a requoted literal fails the test run.",
        kind="learning",
        evidence="a1b2c3 and c3d4e5",
    )

    assert "Remembered run-black-first" in message
    stored = store.load_fact("run-black-first")
    assert stored is not None
    assert stored.kind == KIND_LEARNING
    assert stored.evidence == "a1b2c3 and c3d4e5"


def test_a_revision_that_does_not_repeat_the_evidence_keeps_it(store_dir):
    """An omitted argument keeps its stored value, the way every other field does."""
    remember("learned", "First wording.", kind="learning", evidence="a1b2c3")
    remember("learned", "Second wording.")

    stored = store.load_fact("learned")

    assert stored is not None
    assert stored.claim == "Second wording."
    assert stored.kind == KIND_LEARNING
    assert stored.evidence == "a1b2c3"


def test_evidence_on_a_fact_is_refused(store_dir):
    """A fact was told or seen once, so it has no encounters to name."""
    message = remember("plain", "A plain fact.", evidence="a1b2c3")

    assert "belongs to a learning" in message
    assert store.load_fact("plain") is None


def test_converting_learning_to_fact_clears_learning_only_evidence(store_dir):
    remember(
        "run-black-first",
        "Run black before pytest.",
        kind="learning",
        evidence="session-a, session-b",
    )
    remember(
        "run-black-first",
        "Run black before pytest.",
        kind="fact",
    )
    stored = store.load_fact("run-black-first")
    assert stored is not None
    assert stored.kind == "fact"
    assert stored.evidence == ""


def test_updating_learning_evidence_without_repeating_kind_succeeds(store_dir):
    remember(
        "run-black-first",
        "Run black before pytest.",
        kind="learning",
        evidence="session-a",
    )
    message = remember(
        "run-black-first",
        "Run black before pytest; it avoids failures.",
        evidence="session-a, session-b",
    )

    assert "Remembered run-black-first" in message
    stored = store.load_fact("run-black-first")
    assert stored is not None
    assert stored.kind == KIND_LEARNING
    assert stored.evidence == "session-a, session-b"
