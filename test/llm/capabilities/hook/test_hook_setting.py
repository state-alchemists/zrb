"""A deployment's key for one built-in hook beats what the hook ships with.

Order, for both settings: the hook's own `LLM_HOOK_<NAME>_<PART>` key, then the
value the hook's config carries, then nothing (the caller's own fallback).
"""

from zrb.config.config import CFG
from zrb.llm.capabilities.hook.hook_setting import (
    read_hook_setting,
    resolve_hook_model,
    resolve_hook_thinking,
)

_PREFIX = CFG.ENV_PREFIX


def test_a_hooks_own_model_key_beats_its_config(monkeypatch):
    monkeypatch.setenv(f"{_PREFIX}_LLM_HOOK_MEMORY_REVIEWER_MODEL", "cheap")
    assert resolve_hook_model("memory-reviewer", "from-config") == "cheap"


def test_a_hooks_model_falls_back_to_its_config(monkeypatch):
    monkeypatch.delenv(f"{_PREFIX}_LLM_HOOK_MEMORY_REVIEWER_MODEL", raising=False)
    assert resolve_hook_model("memory-reviewer", "from-config") == "from-config"


def test_a_hooks_model_is_nothing_when_nothing_names_one(monkeypatch):
    monkeypatch.delenv(f"{_PREFIX}_LLM_HOOK_MEMORY_REVIEWER_MODEL", raising=False)
    assert resolve_hook_model("memory-reviewer", None) is None


def test_an_empty_model_key_is_unset(monkeypatch):
    monkeypatch.setenv(f"{_PREFIX}_LLM_HOOK_MEMORY_REVIEWER_MODEL", "")
    assert resolve_hook_model("memory-reviewer", "from-config") == "from-config"


def test_a_hooks_own_thinking_key_beats_its_config(monkeypatch):
    monkeypatch.setenv(f"{_PREFIX}_LLM_HOOK_FINISH_NUDGE_THINKING", "low")
    assert resolve_hook_thinking("finish-nudge", True) == "low"


def test_thinking_off_in_the_key_is_a_value_not_an_absence(monkeypatch):
    monkeypatch.setenv(f"{_PREFIX}_LLM_HOOK_FINISH_NUDGE_THINKING", "off")
    assert resolve_hook_thinking("finish-nudge", True) is False


def test_a_hooks_thinking_falls_back_to_its_config_then_to_nothing(monkeypatch):
    monkeypatch.delenv(f"{_PREFIX}_LLM_HOOK_FINISH_NUDGE_THINKING", raising=False)
    assert resolve_hook_thinking("finish-nudge", "high") == "high"
    assert resolve_hook_thinking("finish-nudge", False) is False
    assert resolve_hook_thinking("finish-nudge", None) is None


def test_a_hook_without_a_declared_key_reads_as_unset(monkeypatch):
    monkeypatch.setenv(f"{_PREFIX}_LLM_HOOK_MY_OWN_MODEL", "ignored")
    assert read_hook_setting("my-own", "MODEL") is None
    assert read_hook_setting(None, "MODEL") is None
    assert resolve_hook_model("my-own", "from-file") == "from-file"
    assert resolve_hook_thinking(None, "low") == "low"
