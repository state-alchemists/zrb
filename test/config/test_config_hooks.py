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
