"""Language-agnostic BM25/IDF search, guarded 4-grams, body-off recall and metadata cache."""

import json
import os

import pytest

from zrb.config.config import CFG
from zrb.llm.capabilities.hook.builtin.memory_recall import recall_text
from zrb.llm.capabilities.prompt.memory_context import (
    get_core_claims,
    render_memory_block,
    render_memory_delta,
)
from zrb.llm.contracts.memory import paths, search, store
from zrb.llm.contracts.memory.model import Fact
from zrb.llm.contracts.memory.search_index import (
    extract_ngrams,
    tokenize,
)


@pytest.fixture
def store_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(CFG, "LLM_MEMORY_DIR", str(tmp_path / "memory"), raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_ENABLED", True, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_GIT_ENABLED", False, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_LOCK_TIMEOUT", 5.0, raising=False)
    paths.ensure_store()
    return tmp_path / "memory"


def _save(**fields):
    fields.setdefault("updated", "2026-12-28T10:00:00")
    fact = Fact(**fields)
    store.save_fact(fact)
    return fact


def test_tokenizer_splits_identifiers_and_keeps_compounds():
    tokens = tokenize("SearchMemory touches ledger-core and user_auth_token")
    assert "searchmemory" in tokens
    assert "search" in tokens
    assert "memory" in tokens
    assert "ledger-core" in tokens
    assert "ledger" in tokens
    assert "core" in tokens
    assert "user_auth_token" in tokens
    assert "auth" in tokens


def test_guarded_ngrams_skip_short_tokens_and_keep_cjk_bigrams():
    assert extract_ngrams(["api", "db", "all", "four"]) == set()
    grams = extract_ngrams(["mengirim"])
    assert "giri" in grams
    assert "irim" in grams
    cjk_grams = extract_ngrams(["日本語テスト"])
    assert "日本" in cjk_grams
    assert "本語" in cjk_grams


def test_indonesian_morphology_matches_without_a_stemmer(store_dir):
    _save(
        id="kirim-notifikasi",
        claim="Layanan pengiriman notifikasi memakai antrean Redis.",
    )
    hits = search.search("cara mengirim notifikasi")
    assert [hit.id for hit in hits] == ["kirim-notifikasi"]


def test_english_inflection_matches_via_guarded_4grams(store_dir):
    _save(
        id="deploy-pipeline",
        claim="Production deployments run through GitHub Actions.",
    )
    hits = search.search("deployed workflow")
    assert [hit.id for hit in hits] == ["deploy-pipeline"]


def test_cjk_queries_match_without_whitespace_boundaries(store_dir):
    _save(
        id="tokyo-cluster",
        claim="東京クラスタの接続先はポート5432です。",
    )
    hits = search.search("東京クラスタ")
    assert [hit.id for hit in hits] == ["tokyo-cluster"]


def test_corpus_idf_prefers_rare_terms_in_any_language(store_dir):
    for idx in range(6):
        _save(
            id=f"note-{idx}",
            claim=f"Catatan umum yang selalu muncul untuk layanan {idx}.",
        )
    _save(
        id="rare-target",
        claim="Catatan umum untuk sertifikat khusus.",
    )
    hits = search.search("catatan umum yang sertifikat")
    assert hits[0].id == "rare-target"


def test_camel_case_and_kebab_case_queries_find_identifiers(store_dir):
    _save(
        id="ledger-core-rule",
        claim="The ledger-core service requires dual approval.",
        cues=("ledger-core",),
    )
    _save(
        id="search-memory-note",
        claim="SearchMemory returns pointers rather than bodies.",
    )
    assert [h.id for h in search.search("ledger")] == ["ledger-core-rule"]
    assert [h.id for h in search.search("SearchMemory")] == ["search-memory-note"]


def test_include_body_false_keeps_bodies_off_search_and_recall(store_dir):
    _save(
        id="body-only",
        claim="An unrelated headline.",
        body="Secret deploy-token lives in vault.",
    )
    assert search.search("deploy-token", include_body=False) == []
    assert [h.id for h in search.search("deploy-token", include_body=True)] == [
        "body-only"
    ]
    assert recall_text("where is deploy-token stored?") == ""


def test_one_word_prompt_recalls_exact_cue_but_not_filler(store_dir):
    _save(
        id="umg-special-subdirs",
        claim="Special UMG subdirectories need dual approval.",
        cues=("ledger-core", "audit-sink"),
        closed_set=True,
    )
    assert recall_text("continue") == ""
    recalled = recall_text("ledger-core?")
    assert "umg-special-subdirs" in recalled
    assert "dual approval" in recalled


def test_disposable_meta_cache_serves_cold_subject_reads_and_recovers(
    store_dir, tmp_path, monkeypatch
):
    _save(id="alpha", claim="Alpha is cached.", body="very long body text")
    _save(id="beta", claim="Beta is cached.", body="another long body text")
    # First read populates .state/entries-meta.json
    assert [f.id for f in store.load_facts()] == ["alpha", "beta"]
    meta_path = store_dir / ".state" / "entries-meta.json"
    assert meta_path.is_file()

    # Force a cold in-memory cache by switching to another store and back
    other = tmp_path / "other"
    monkeypatch.setattr(CFG, "LLM_MEMORY_DIR", str(other), raising=False)
    paths.ensure_store()
    assert store.load_facts() == []

    monkeypatch.setattr(CFG, "LLM_MEMORY_DIR", str(store_dir), raising=False)
    reads: list[str] = []
    real_read = store.read_document
    monkeypatch.setattr(
        store, "read_document", lambda p: reads.append(p) or real_read(p)
    )

    # Subject-only read hits .state/entries-meta.json without opening .md files
    metas = store.load_facts(include_bodies=False)
    assert [f.id for f in metas] == ["alpha", "beta"]
    assert reads == []

    # Full read loads bodies when requested
    full = store.load_facts(include_bodies=True)
    assert [f.body for f in full] == ["very long body text", "another long body text"]
    assert len(reads) == 2

    # Corrupt cache degrades cleanly to reading disk
    meta_path.write_text("{corrupt json", encoding="utf-8")
    monkeypatch.setattr(CFG, "LLM_MEMORY_DIR", str(other), raising=False)
    store.load_facts()
    monkeypatch.setattr(CFG, "LLM_MEMORY_DIR", str(store_dir), raising=False)
    recovered = store.load_facts(include_bodies=False)
    assert [f.id for f in recovered] == ["alpha", "beta"]
    assert json.loads(meta_path.read_text(encoding="utf-8"))["schema"] == 2


def test_weak_suffix_ngram_overlap_does_not_match_unrelated_words(store_dir):
    """Sharing only two trailing 4-grams (e.g. `ctio`, `tion`) must not false-match."""
    _save(id="protection-flag", claim="Protection is enabled.")
    assert search.search("production") == []


def test_malformed_field_types_in_meta_cache_fall_back_to_disk(
    store_dir, tmp_path, monkeypatch
):
    """Valid JSON with `tags: null` or `cues: null` degrades to disk reparse."""
    _save(id="alpha", claim="Alpha is valid.", tags=("ops",), cues=("alpha-dir",))
    assert [f.id for f in store.load_facts()] == ["alpha"]
    meta_path = store_dir / ".state" / "entries-meta.json"
    payload = json.loads(meta_path.read_text(encoding="utf-8"))
    payload["entries"]["alpha.md"]["fact"]["tags"] = None
    payload["entries"]["alpha.md"]["fact"]["cues"] = None
    meta_path.write_text(json.dumps(payload), encoding="utf-8")

    # Force cold reload from the corrupted metadata cache
    other = tmp_path / "other"
    monkeypatch.setattr(CFG, "LLM_MEMORY_DIR", str(other), raising=False)
    paths.ensure_store()
    store.load_facts()
    monkeypatch.setattr(CFG, "LLM_MEMORY_DIR", str(store_dir), raising=False)

    hits = search.search("alpha", include_body=False)
    assert [h.id for h in hits] == ["alpha"]
    assert hits[0].tags == ("ops",)
    assert hits[0].cues == ("alpha-dir",)


def test_single_character_claim_term_is_searchable(store_dir):
    """A 1-character word in a claim is indexed and searchable even when id differs."""
    _save(id="setting", claim="X is enabled.")
    hits = search.search("x")
    assert [hit.id for hit in hits] == ["setting"]


def test_numeric_and_ascii_tokens_embedded_in_cjk_text_are_searchable(store_dir):
    _save(id="tokyo-cluster-port", claim="東京クラスタの接続先はポート5432です。")
    assert [h.id for h in search.search("5432")] == ["tokyo-cluster-port"]


def test_memory_context_uses_meta_cache_without_rewriting_on_clean_cold_hit(
    store_dir, tmp_path, monkeypatch
):
    """Block, delta and core checks read frontmatter only and skip clean rewrites."""
    _save(
        id="pin-one",
        claim="Pinned claim one.",
        pin=True,
        body="vault-secret-xyz evidence body",
    )
    _save(
        id="loop-one",
        claim="Open loop one.",
        kind="loop",
        body="more evidence text",
    )
    _save(id="plain-one", claim="Unpinned detail.", body="extra evidence text")
    assert len(store.load_facts(include_bodies=False)) == 3
    meta_path = store_dir / ".state" / "entries-meta.json"
    before_stat = os.stat(meta_path)

    # Force a cold in-process cache.
    other = tmp_path / "other"
    monkeypatch.setattr(CFG, "LLM_MEMORY_DIR", str(other), raising=False)
    paths.ensure_store()
    store.load_facts(include_bodies=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_DIR", str(store_dir), raising=False)

    fact_reads: list[str] = []
    real_read = store.read_document
    facts_prefix = str(store_dir / "facts")

    def _spy_read(path: str) -> str:
        if path.startswith(facts_prefix):
            fact_reads.append(path)
        return real_read(path)

    monkeypatch.setattr(store, "read_document", _spy_read)

    assert get_core_claims() == frozenset({"pin-one", "loop-one"})
    block = render_memory_block()
    assert block is not None and "pin-one" in block and "loop-one" in block
    assert render_memory_delta() is None
    assert fact_reads == []
    after_stat = os.stat(meta_path)
    assert (after_stat.st_ino, after_stat.st_mtime_ns) == (
        before_stat.st_ino,
        before_stat.st_mtime_ns,
    )

    # A subsequent body search in the same process still loads bodies from disk.
    body_hits = search.search("vault-secret-xyz", include_body=True)
    assert [hit.id for hit in body_hits] == ["pin-one"]
    assert len(fact_reads) == 3

    # Deleting a fact file still prunes the metadata cache on the next cold read.
    os.remove(store_dir / "facts" / "plain-one.md")
    monkeypatch.setattr(CFG, "LLM_MEMORY_DIR", str(other), raising=False)
    store.load_facts(include_bodies=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_DIR", str(store_dir), raising=False)
    remaining = store.load_facts(include_bodies=False)
    assert [f.id for f in remaining] == ["loop-one", "pin-one"]
    cached_entries = json.loads(meta_path.read_text(encoding="utf-8"))["entries"]
    assert "plain-one.md" not in cached_entries
