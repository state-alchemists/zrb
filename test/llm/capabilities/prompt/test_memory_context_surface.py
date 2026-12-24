"""The block and the delta say what they showed; a ledger with one writer lies."""

import pytest

from zrb.config.config import CFG
from zrb.llm.capabilities.prompt import memory_context
from zrb.llm.contracts.memory import paths, store, surface
from zrb.llm.contracts.memory.model import Fact

_STAMP = "2026-12-24T10:00:00"


@pytest.fixture
def store_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(CFG, "LLM_MEMORY_DIR", str(tmp_path / "memory"), raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_GIT_ENABLED", False, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_ENABLED", True, raising=False)
    paths.ensure_store()
    return tmp_path / "memory"


def _save(**fields):
    fields.setdefault("updated", _STAMP)
    store.save_fact(Fact(**fields))


def test_the_block_records_the_pinned_claims_it_carries(store_dir):
    """A pinned claim rides in every prompt, so it can be cited and nothing knew.

    The cue wrote its claims and the block wrote none, so `/usage` reported one
    layer's hit rate while reading as the store's.
    """
    _save(id="pinned-claim", claim="A pinned claim about deploys.", pin=True)
    memory_context.render_memory_block()
    summary = surface.summarize(source=surface.SOURCE_CORE)
    assert summary.surfaced == 1
    assert summary.by_source == {surface.SOURCE_CORE: 1}


def test_a_claim_the_block_carried_can_then_be_counted_as_cited(store_dir):
    _save(id="pinned-claim", claim="A pinned claim about deploys.", pin=True)
    memory_context.render_memory_block()
    surface.record_cited("pinned-claim holds.")
    assert surface.summarize().cited == 1


def test_the_delta_records_the_claim_it_announced(store_dir):
    """A claim recorded at turn four reaches the reader in the delta, not the core."""
    memory_context.render_memory_block()
    _save(id="new-claim", claim="A claim recorded after the block went in.")
    memory_context.render_memory_delta()
    summary = surface.summarize(source=surface.SOURCE_DELTA)
    assert summary.surfaced == 1
    assert summary.by_source == {surface.SOURCE_DELTA: 1}
