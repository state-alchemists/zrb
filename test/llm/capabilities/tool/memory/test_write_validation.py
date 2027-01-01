"""Tests for write-time scope normalization, line-break validation, and write replies."""

from __future__ import annotations

import typing

import pytest

from zrb.config.config import CFG
from zrb.llm.capabilities.tool.memory import remember, search_memory
from zrb.llm.contracts.memory import paths, store


@pytest.fixture
def store_dir(tmp_path, monkeypatch):
    root = tmp_path / "memory"
    monkeypatch.setattr(CFG, "LLM_MEMORY_DIR", str(root), raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_CORE_MAX_CHARS", 4_000, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_GIT_ENABLED", False, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_LOCK_TIMEOUT", 5.0, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_SCOPE", "work/acme", raising=False)
    paths.ensure_store()
    return root


def test_remember_normalizes_scope_before_validation(store_dir):
    reply = remember(
        "acme-rule",
        "Acme uses port 8080.",
        pin=True,
        scope="project:Work/Acme/",
    )
    assert "Remembered acme-rule" in reply
    fact = store.load_fact("acme-rule")
    assert fact is not None and fact.scope == "work/acme"

    diary_reply = remember(
        "2026-12-28",
        "Acme day.",
        kind="diary",
        body="Worked on acme.",
        handover="Check deploy.",
        scope="project:Work/Acme/",
    )
    assert "Remembered the day 2026-12-28" in diary_reply
    diary = store.load_diary("2026-12-28")
    assert diary is not None
    assert diary.handover_for_scope("work/acme") == ("work/acme", "Check deploy.")


def test_remember_refuses_line_breaks_in_tags_applies_when_and_source(store_dir):
    assert (
        "nothing was written"
        in remember("bad-tag", "Claim.", tags=["good", "bad\ntag"]).lower()
    )
    assert store.load_fact("bad-tag") is None

    assert (
        "nothing was written"
        in remember("bad-applies", "Claim.", applies_when="until\nchanged").lower()
    )
    assert store.load_fact("bad-applies") is None

    assert (
        "nothing was written"
        in remember("bad-source", "Claim.", source="user\ninjected: true").lower()
    )
    assert store.load_fact("bad-source") is None

    assert (
        "nothing was written"
        in remember(
            "2026-12-28",
            "A day.",
            kind="diary",
            body="Body.",
            source="user\ninjected: true",
        ).lower()
    )
    assert store.load_diary("2026-12-28") is None


def test_remember_does_not_claim_expired_pin_is_in_the_core(store_dir):
    with store.as_of("2026-12-28"):
        reply = remember(
            "already-expired",
            "Old freeze.",
            pin=True,
            until="2020-01-01",
        )
    assert "Remembered already-expired" in reply
    assert "(in the core;" not in reply
    assert "expired as of 2020-01-01, not in the core" in reply


def test_search_memory_description_does_not_claim_stop_words_are_dropped():
    hints = typing.get_type_hints(search_memory, include_extras=True)
    desc = hints["query"].__metadata__[0].description
    assert "Stop words are dropped" not in desc
    assert "IDF" in desc
