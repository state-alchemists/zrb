"""The per-hook model and thinking keys: declared, parsed like the globals,
and unset when empty so the hook falls back."""

import pytest

from zrb.config.config import Config

_HOOKS = ["MEMORY_REVIEWER", "FINISH_NUDGE", "MEMORY_WEEK"]


@pytest.mark.parametrize("hook", _HOOKS)
def test_a_hooks_model_key_reads_its_string(monkeypatch, hook):
    monkeypatch.setenv(f"ZRB_LLM_HOOK_{hook}_MODEL", "ollama:mimo-v2.6-flash")
    assert getattr(Config(), f"LLM_HOOK_{hook}_MODEL") == "ollama:mimo-v2.6-flash"


@pytest.mark.parametrize("hook", _HOOKS)
@pytest.mark.parametrize("part", ["MODEL", "THINKING"])
def test_a_hooks_key_is_unset_by_default_and_when_empty(monkeypatch, hook, part):
    key = f"ZRB_LLM_HOOK_{hook}_{part}"
    monkeypatch.delenv(key, raising=False)
    assert getattr(Config(), f"LLM_HOOK_{hook}_{part}") is None

    monkeypatch.setenv(key, "")
    assert getattr(Config(), f"LLM_HOOK_{hook}_{part}") is None


@pytest.mark.parametrize("hook", _HOOKS)
@pytest.mark.parametrize(
    "raw, expected",
    [
        ("off", False),
        ("false", False),
        ("on", True),
        ("true", True),
        ("low", "low"),
        (" HIGH ", "high"),
        ("xhigh", "xhigh"),
    ],
)
def test_a_hooks_thinking_key_parses_like_llm_thinking(
    monkeypatch, hook, raw, expected
):
    monkeypatch.setenv(f"ZRB_LLM_HOOK_{hook}_THINKING", raw)
    assert getattr(Config(), f"LLM_HOOK_{hook}_THINKING") == expected


def test_a_hooks_thinking_key_reports_a_bad_value_under_its_own_name(monkeypatch):
    monkeypatch.setenv("ZRB_LLM_HOOK_MEMORY_REVIEWER_THINKING", "sometimes")
    with pytest.raises(ValueError, match="ZRB_LLM_HOOK_MEMORY_REVIEWER_THINKING"):
        Config().LLM_HOOK_MEMORY_REVIEWER_THINKING


def test_the_log_only_hooks_have_no_keys():
    config = Config()
    for hook in ("MEMORY_EVENT_LOG", "MEMORY_INTERRUPT_LOG", "MEMORY_RECALL"):
        assert not hasattr(config, f"LLM_HOOK_{hook}_MODEL")
        assert not hasattr(config, f"LLM_HOOK_{hook}_THINKING")


_TIMEOUT_DEFAULTS = {"MEMORY_REVIEWER": 90, "MEMORY_WEEK": 60}


@pytest.mark.parametrize("hook, default", _TIMEOUT_DEFAULTS.items())
def test_a_hooks_timeout_key_defaults_to_what_the_hook_shipped_with(
    monkeypatch, hook, default
):
    key = f"ZRB_LLM_HOOK_{hook}_TIMEOUT"
    monkeypatch.delenv(key, raising=False)
    assert getattr(Config(), f"LLM_HOOK_{hook}_TIMEOUT") == default

    monkeypatch.setenv(key, "")
    assert getattr(Config(), f"LLM_HOOK_{hook}_TIMEOUT") == default


@pytest.mark.parametrize("hook", _TIMEOUT_DEFAULTS)
def test_a_hooks_timeout_key_reads_its_seconds(monkeypatch, hook):
    monkeypatch.setenv(f"ZRB_LLM_HOOK_{hook}_TIMEOUT", "150")
    assert getattr(Config(), f"LLM_HOOK_{hook}_TIMEOUT") == 150


@pytest.mark.parametrize("hook", _TIMEOUT_DEFAULTS)
@pytest.mark.parametrize("raw", ["soon", "1.5", "0", "-30"])
def test_a_hooks_timeout_key_reports_a_bad_value_under_its_own_name(
    monkeypatch, hook, raw
):
    key = f"ZRB_LLM_HOOK_{hook}_TIMEOUT"
    monkeypatch.setenv(key, raw)
    with pytest.raises(ValueError, match=key):
        getattr(Config(), f"LLM_HOOK_{hook}_TIMEOUT")


def test_the_finish_judge_keeps_its_own_timeout_key():
    config = Config()
    assert not hasattr(config, "LLM_HOOK_FINISH_NUDGE_TIMEOUT")
    assert config.LLM_FINISH_NUDGE_TIMEOUT == 45
