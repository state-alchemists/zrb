"""The turn trace is opt-in: off it writes and measures nothing, on it appends
one JSON line per stage to `trace-YYYY-MM.jsonl` beside the usage log."""

import json
import os
from unittest.mock import patch

import pytest

from zrb.llm.contracts.config.model_resolver import apply_model_hooks
from zrb.llm.contracts.shared.agent_state import current_turn_id
from zrb.llm.contracts.shared.turn_trace import (
    is_trace_enabled,
    label_callable,
    label_model,
    trace_event,
)


@pytest.fixture
def trace_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("ZRB_LLM_USAGE_DIR", str(tmp_path))
    return tmp_path


def read_trace(directory) -> list[dict]:
    lines: list[dict] = []
    for name in sorted(os.listdir(directory)):
        if name.startswith("trace-"):
            with open(os.path.join(directory, name), encoding="utf-8") as handle:
                lines.extend(json.loads(line) for line in handle)
    return lines


def test_the_trace_is_off_by_default(trace_dir):
    assert is_trace_enabled() is False


def test_off_writes_nothing_and_touches_no_file_system(trace_dir):
    with (
        patch("zrb.llm.contracts.shared.turn_trace.os.makedirs") as makedirs,
        patch("builtins.open") as opened,
    ):
        trace_event("hook", hook="x")
    makedirs.assert_not_called()
    opened.assert_not_called()
    assert os.listdir(trace_dir) == []


def test_on_writes_one_line_with_the_common_fields(trace_dir, monkeypatch):
    monkeypatch.setenv("ZRB_LLM_TRACE_ENABLED", "on")
    token = current_turn_id.set("turn-1")
    try:
        trace_event("hook", hook="finish-nudge", outcome="blocked")
    finally:
        current_turn_id.reset(token)

    (line,) = read_trace(trace_dir)
    assert line["stage"] == "hook"
    assert line["turn"] == "turn-1"
    assert line["hook"] == "finish-nudge"
    assert {"timestamp", "session", "component"} <= set(line)


def test_a_trace_that_cannot_be_written_never_raises(trace_dir, monkeypatch):
    monkeypatch.setenv("ZRB_LLM_TRACE_ENABLED", "on")
    with patch(
        "zrb.llm.contracts.shared.turn_trace.os.makedirs", side_effect=OSError("full")
    ):
        trace_event("hook")


def test_a_getter_chain_is_named_in_model_resolve(trace_dir, monkeypatch):
    monkeypatch.setenv("ZRB_LLM_TRACE_ENABLED", "on")

    def borg_getter(model):
        return "borg:model"

    resolved = apply_model_hooks("openai:gpt-4o", borg_getter, None)

    assert resolved == "borg:model"
    (line,) = read_trace(trace_dir)
    assert line["stage"] == "model_resolve"
    assert line["requested"] == "openai:gpt-4o"
    assert line["getter"].endswith("borg_getter")
    assert line["resolved"] == "borg:model"


def test_labels_name_a_model_and_a_callable():
    assert label_model("a:b") == "a:b"
    assert label_model(None) == "NoneType"
    assert label_callable(None) == ""
    assert label_callable(test_labels_name_a_model_and_a_callable).endswith(
        "test_labels_name_a_model_and_a_callable"
    )
