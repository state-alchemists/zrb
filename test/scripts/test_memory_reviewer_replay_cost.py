"""Test the memory-reviewer replay harness: pricing, the summary, tool calls and cold cost.

The script is loaded by path because ``scripts/`` is outside the project
Python path; registration in ``sys.modules`` is required by its dataclasses.
"""

import importlib.util
import json
import sys
from pathlib import Path

import pytest
from pydantic_ai.messages import (
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
_NAME = "memory_reviewer_replay"
# Loaded once per session and shared: the split test files must see one module,
# because its dataclasses are registered under its name in ``sys.modules``.
replay = sys.modules.get(_NAME)
if replay is None:
    _SPEC = importlib.util.spec_from_file_location(
        _NAME, REPO_ROOT / "scripts" / "memory_reviewer_replay.py"
    )
    assert _SPEC is not None and _SPEC.loader is not None
    replay = importlib.util.module_from_spec(_SPEC)
    sys.modules[_NAME] = replay
    _SPEC.loader.exec_module(replay)


def _user(text: str) -> ModelRequest:
    return ModelRequest(parts=[UserPromptPart(content=text)])


def _answer(text: str = "done") -> ModelResponse:
    return ModelResponse(parts=[TextPart(content=text)])


def _call(name: str = "Read") -> ModelResponse:
    return ModelResponse(
        parts=[ToolCallPart(tool_name=name, args="{}", tool_call_id="c")]
    )


def _ret() -> ModelRequest:
    return ModelRequest(
        parts=[ToolReturnPart(tool_name="Read", content="x", tool_call_id="c")]
    )


# --- pricing -----------------------------------------------------------------


def test_request_cost_prices_cached_and_uncached_input_apart():
    row = {
        "model": "deepseek-v4.1-flash",
        "input_tokens": 1_000_000,
        "cache_read_tokens": 400_000,
        "output_tokens": 100_000,
    }
    # 0.6M uncached at 0.30, 0.4M cached at 0.006, 0.1M out at 1.20.
    assert replay.request_cost(row) == pytest.approx(0.18 + 0.0024 + 0.12)


def test_request_cost_matches_a_prefixed_model_and_withholds_an_unknown_one():
    assert replay.request_cost({"model": "x/mimo-v2.6-flash", "input_tokens": 1}) >= 0
    assert replay.request_cost({"model": "mystery", "input_tokens": 1}) is None


@pytest.mark.parametrize(
    "model",
    [
        "ollama:deepseek-v4.1-flash:cloud",
        "deepseek-v4.1-flash:latest",
        "x/deepseek-v4.1-flash",
    ],
)
def test_price_for_sees_through_a_provider_prefix_and_an_ollama_tag(model):
    assert replay.price_for(model) == replay.PRICES["deepseek-v4.1-flash"]


@pytest.mark.parametrize(
    "model", ["deepseek-v4.1-flash-reasoning", "ollama:mimo-v2.6-flash-thinking:cloud"]
)
def test_price_for_withholds_a_variant_that_only_contains_a_known_name(model):
    assert replay.price_for(model) is None


def test_parse_prices_and_env_refuse_bad_input():
    assert replay.parse_prices(["m=1,2,3"]) == {"m": (1.0, 2.0, 3.0)}
    with pytest.raises(SystemExit):
        replay.parse_prices(["m=1,2"])
    with pytest.raises(SystemExit):
        replay.parse_env(["ZRB_LLM_MEMORY_DIR=/elsewhere"])
    assert replay.parse_env(["A=b=c"]) == {"A": "b=c"}


# --- summary -----------------------------------------------------------------


def _result(turn_id, **over):
    base = {
        "id": turn_id,
        "ok": True,
        "cost": 0.01,
        "requests": 2,
        "output_tokens": 100,
        "reasoning_tokens": 0,
        "input_tokens": 1000,
        "uncached_tokens": 400,
        "cache_read_tokens": 600,
        "writes": 1,
        "skipped": False,
        "diary_touched": True,
        "wall_s": 5.0,
        "models": ["deepseek-v4.1-flash"],
    }
    return {**base, **over}


def test_summarize_means_cover_the_reviews_that_ran():
    summary = replay.summarize(
        [
            _result("a"),
            _result("b", writes=0, skipped=True, diary_touched=False, cost=0.03),
            {"id": "c", "ok": False, "error": "boom"},
        ]
    )
    assert summary["reviews_ok"] == 2
    assert summary["cost_per_review"] == pytest.approx(0.02)
    assert summary["pct_skip"] == 50.0
    assert summary["diary_touch_rate"] == 0.5
    assert summary["errors"] == [{"id": "c", "error": "boom"}]


def test_summarize_withholds_a_cost_it_could_not_price():
    summary = replay.summarize([_result("a"), _result("b", cost=None, models=["x"])])
    assert summary["cost_per_review"] is None
    assert summary["unpriced_models"] == ["x"]


# --- tool calls --------------------------------------------------------------


def test_read_usage_runs_keeps_only_the_reviewers_summed_lines(tmp_path):
    lines = [
        {"hook": "memory-reviewer", "tool_counts": {"Read": 1}},
        {"hook": "finish-nudge", "tool_counts": {"Shell": 9}},
        {"hook": "memory-reviewer", "tool_counts": {"Remember": 2}},
    ]
    (tmp_path / "usage-2026-12.jsonl").write_text(
        "\n".join(json.dumps(line) for line in lines) + "\nnot json\n"
    )
    (tmp_path / "request-2026-12.jsonl").write_text('{"hook": "memory-reviewer"}\n')
    runs = replay.read_usage_runs(tmp_path)
    assert [run["tool_counts"] for run in runs] == [{"Read": 1}, {"Remember": 2}]


def test_tools_of_runs_sums_counts_and_errors_by_name():
    runs = [
        {"tool_counts": {"SearchMemory": 2, "Remember": 1}, "tool_errors": {}},
        {"tool_counts": {"SearchMemory": 1}, "tool_errors": {"Remember": 1}},
        {"tool_counts": None, "tool_errors": None},
    ]
    assert replay.tools_of_runs(runs) == {
        "counts": {"SearchMemory": 3, "Remember": 1},
        "errors": {"Remember": 1},
    }
    assert replay.format_tool_counts({"Remember": 3, "Read": 1}) == "Readx1 Rememberx3"
    assert replay.format_tool_counts({}) == "(no tools)"


def test_tool_stats_averages_per_tool_over_reviews_that_recorded_tools():
    results = [
        _result(
            "a",
            hook_tool_counts={"SearchMemory": 2, "Remember": 1},
            hook_tool_errors={"Remember": 1},
        ),
        _result("b", hook_tool_counts={}, hook_tool_errors={}),
        _result("old"),  # made before tools were recorded: not counted
        {"id": "bad", "ok": False, "hook_tool_counts": {"Read": 5}},
    ]
    stats = replay.tool_stats(results)
    assert stats["tool_reviews"] == 2
    assert stats["tool_calls_per_review"] == {"Remember": 0.5, "SearchMemory": 1.0}
    assert stats["tool_errors_per_review"] == {"Remember": 0.5}
    assert replay.tool_stats([_result("old")]) == {}


# --- cold cost ---------------------------------------------------------------


def _row(index, input_tokens, cache_read, output_tokens):
    return {
        "model": "deepseek-v4.1-flash",
        "index": index,
        "input_tokens": input_tokens,
        "cache_read_tokens": cache_read,
        "output_tokens": output_tokens,
    }


def test_cold_cost_bills_cache_a_review_could_not_have_made_as_uncached():
    rows = [_row(0, 10_000, 9_000, 100), _row(1, 10_500, 10_400, 50)]
    # Request 0 may read STATIC_PREFIX_TOKENS; request 1 at most 10_000 + 100.
    expected = replay.request_cost(
        rows[0], replay.STATIC_PREFIX_TOKENS
    ) + replay.request_cost(rows[1], 10_100)
    assert replay.cold_cost(rows) == pytest.approx(expected)
    assert replay.cold_cost(rows) > sum(replay.request_cost(r) for r in rows)


def test_cold_cost_equals_the_bill_when_nothing_was_borrowed():
    rows = [_row(0, 5_000, 4_224, 100), _row(1, 5_200, 5_100, 20)]
    assert replay.cold_cost(rows) == pytest.approx(
        sum(replay.request_cost(r) for r in rows)
    )


def test_cold_cost_withholds_an_unpriced_model():
    assert replay.cold_cost([{"model": "mystery", "index": 0}]) is None


def test_summarize_reports_cold_cost_and_withholds_it_when_missing():
    summary = replay.summarize(
        [_result("a", cold_cost=0.02), _result("b", cold_cost=0.04)]
    )
    assert summary["cold_cost_per_review"] == pytest.approx(0.03)
    assert summary["cost_per_review"] == pytest.approx(0.01)
    missing = replay.summarize([_result("a", cold_cost=None)])
    assert missing["cold_cost_per_review"] is None
