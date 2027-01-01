"""Regression tests for cue extraction, 2-char CJK search, tokenization, and scoring."""

from __future__ import annotations

import pytest

from zrb.config.config import CFG
from zrb.llm.contracts.memory import paths, search, store
from zrb.llm.contracts.memory.model import Diary, Fact
from zrb.llm.contracts.memory.search_index import extract_cue_candidates, tokenize


@pytest.fixture
def store_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(CFG, "LLM_MEMORY_DIR", str(tmp_path / "memory"), raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_GIT_ENABLED", False, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_LOCK_TIMEOUT", 5.0, raising=False)
    paths.ensure_store()
    return tmp_path / "memory"


def _save(**fields):
    fields.setdefault("updated", "2026-12-30T10:00:00")
    fact = Fact(**fields)
    store.save_fact(fact)
    return fact


def test_dotfile_cues_match_as_whole_names_and_in_paths(store_dir):
    _save(id="env-rule", claim="Never commit .env secrets.", cues=(".env",))
    _save(
        id="env-local-rule",
        claim="Local overrides live in .env.local.",
        cues=(".env.local",),
    )
    _save(
        id="scope-file",
        claim="Scope overrides live in .zrb-scope.",
        cues=(".zrb-scope", ".gitignore"),
    )

    assert [h.id for h in search.cue_hits("edit .env.")] == ["env-rule"]
    assert [h.id for h in search.cue_hits("/abs/repo/.env.local")] == ["env-local-rule"]
    assert [h.id for h in search.cue_hits("cat /work/.zrb-scope")] == ["scope-file"]
    assert [h.id for h in search.cue_hits("check .gitignore")] == ["scope-file"]
    assert ".env" in extract_cue_candidates("open .env.")


def test_colon_and_separator_cues_match_whole_and_subparts(store_dir):
    _save(id="pg16", claim="Database pins postgres:16.", cues=("postgres:16",))
    _save(id="pg-gen", claim="Postgres uses SSL.", cues=("postgres",))
    _save(id="local-db", claim="Local port is 5432.", cues=("localhost:5432",))
    _save(id="cfg", claim="Config uses YAML.", cues=("config.yaml",))
    _save(
        id="compose", claim="Compose file pins services.", cues=("docker-compose.yml",)
    )
    _save(id="prod-host", claim="Prod host needs jump box.", cues=("prod.internal",))

    assert {h.id for h in search.cue_hits("docker run postgres:16")} == {
        "pg16",
        "pg-gen",
    }
    assert [h.id for h in search.cue_hits("psql postgres://localhost:5432/app")] == [
        "local-db",
        "pg-gen",
    ]
    assert [h.id for h in search.cue_hits("app --config=config.yaml")] == ["cfg"]
    assert [h.id for h in search.cue_hits("CONFIG=docker-compose.yml up")] == [
        "compose"
    ]
    assert [h.id for h in search.cue_hits("ssh deploy@prod.internal")] == ["prod-host"]
    assert {h.id for h in search.cue_hits("IMAGE=postgres:16|cat")} == {
        "pg16",
        "pg-gen",
    }


def test_deep_relative_path_cues_match_absolute_paths(store_dir):
    _save(
        id="cfg-path",
        claim="Config defaults live here.",
        cues=("src/zrb/config.py",),
    )
    _save(
        id="deep-path",
        claim="Search contract lives here.",
        cues=("src/zrb/llm/contracts/memory/search.py",),
    )

    assert [h.id for h in search.cue_hits("/abs/repo/src/zrb/config.py")] == [
        "cfg-path"
    ]
    assert [
        h.id
        for h in search.cue_hits("/abs/repo/src/zrb/llm/contracts/memory/search.py")
    ] == ["deep-path"]


def test_two_char_cjk_words_match_facts_diaries_subjects_and_suggestions(store_dir):
    _save(
        id="prod-settings",
        claim="本番環境の設定ファイルは認証キーで保護されている。",
    )
    store.save_diary(
        Diary(
            id="2026-12-30",
            claim="本番環境の認証設定を更新した。",
            updated="2026-12-30",
        )
    )

    for word in ("設定", "本番", "認証"):
        fact_hits = search.search(word)
        assert [h.id for h in fact_hits] == ["prod-settings"]
        assert search.is_matching_subject(word, fact_hits[0])
        assert search.suggest(word) == ["prod-settings"]
        diary_hits = search.search(word, scope="diary")
        assert [h.id for h in diary_hits] == ["2026-12-30"]

    # Latin 4-grams still require overlap >= 2.
    _save(id="protect", claim="Protection is enabled.")
    assert search.search("production") == []
    _save(id="aaaa-word", claim="Aaaaa is repeated.")
    assert search.search("aaaaab") == []


def test_camel_tokenizer_preserves_unicode_words_and_acronyms_before_digits():
    assert tokenize("Café") == ["café"]
    assert tokenize("Garçon") == ["garçon"]
    assert tokenize("Straße") == ["straße"]

    http_tokens = tokenize("HTTP2Server")
    assert "http2server" in http_tokens
    assert "http" in http_tokens
    assert "server" in http_tokens

    oauth_tokens = tokenize("OAuth2Token")
    assert "auth" in oauth_tokens
    assert "token" in oauth_tokens


def test_cue_only_queries_with_no_word_tokens_still_score_and_match(store_dir):
    _save(id="plus-one", claim="Reaction marker.", cues=("+1",))
    _save(id="double-dash", claim="Flag separator.", cues=("--",))

    hits = search.search("--")
    assert [h.id for h in hits] == ["double-dash"]
    assert search.is_matching_subject("--", hits[0])


def test_per_word_ngram_scoring_blocks_cross_word_pooling_and_respects_exact_terms(
    store_dir,
):
    _save(id="pooled", claim="Confirm the action now.")
    assert search.search("configuration") == []

    _save(id="exact-api", claim="The api listens on localhost.")
    _save(id="fuzzy-deploy", claim="Production deployments run nightly.")
    hits = search.search("api deployed")
    assert [h.id for h in hits] == ["exact-api", "fuzzy-deploy"]
    assert hits[0].score > hits[1].score


def test_search_skip_excludes_ids_before_limit(store_dir):
    for idx in range(12):
        _save(
            id=f"redis-{idx:02d}",
            claim=f"Redis shard {idx} config.",
            updated=f"2026-12-{10 + idx:02d}T10:00:00",
        )
    skip = {f"redis-{idx:02d}" for idx in range(2, 12)}
    hits = search.search("redis", limit=10, skip=skip)
    assert [h.id for h in hits] == ["redis-01", "redis-00"]
