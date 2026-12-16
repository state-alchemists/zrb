"""Test the memory-reviewer replay harness: the LLM judge.

The script is loaded by path because ``scripts/`` is outside the project
Python path; registration in ``sys.modules`` is required by its dataclasses.
"""

import importlib.util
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


# --- judge ---------------------------------------------------------------------


def _full_effects(claim: str = "c", **over) -> dict:
    return {
        "facts_added": [{"id": "f1", "kind": "fact", "claim": claim}],
        "facts_changed": [],
        "facts_forgotten": [],
        "facts_touched": [],
        "diary": [],
        "weeks_changed": [],
        **over,
    }


def _verdict(better="X", x_missed=(), y_wrong=()) -> dict:
    """A marking verdict: `x_missed` are 1-based indices into the expected list."""
    side = {"missed": [], "wrong": [], "needless": [], "diary_ok": True}
    return {
        "x": {**side, "missed": list(x_missed)},
        "y": {**side, "wrong": list(y_wrong), "diary_ok": False},
        "better": better,
        "reason": "because",
    }


def test_extract_sections_keeps_only_the_named_sections_verbatim():
    markdown = (
        "# T\n\n## Task\nskip me\n\n## What to record\n| a | b |\n\n## Never\n- x\n"
    )
    assert replay.extract_sections(markdown, ("What to record", "Never")) == (
        "## What to record\n| a | b |\n\n## Never\n- x"
    )


def test_reviewer_criteria_comes_from_the_shipped_prompt():
    criteria = replay.reviewer_criteria()
    assert "A preference, correction, or convention the user stated" in criteria
    assert "Never file `[SYSTEM ` text as theirs" in criteria


def test_side_mapping_is_stable_per_turn_and_balances_the_sides():
    ids = [f"turn-{i}" for i in range(200)]
    first = [replay.side_mapping(i, 0) for i in ids]
    assert first == [replay.side_mapping(i, 0) for i in ids]
    assert all(m in ({"X": "A", "Y": "B"}, {"X": "B", "Y": "A"}) for m in first)
    x_is_a = sum(1 for m in first if m["X"] == "A")
    assert 70 < x_is_a < 130
    assert first != [replay.side_mapping(i, 1) for i in ids]


def test_format_effects_for_judge_shows_what_a_rewrite_replaced():
    effects = _full_effects(
        facts_changed=[
            {
                "id": "f2",
                "kind": "pref",
                "fields": ["claim"],
                "claim_before": "old words",
                "claim": "new words",
            }
        ],
        facts_forgotten=[
            {"id": "f3", "kind": "loop", "claim": "open thread", "reason": "done"}
        ],
        diary=[
            {
                "day": "2026-12-16",
                "action": "changed",
                "body": {"mode": "appended", "text": "a paragraph"},
                "handover_before": "before",
                "handover": "after",
            }
        ],
    )
    text = replay.format_effects_for_judge(effects)
    assert "+ added [fact] f1: c" in text
    assert "before: old words" in text and "after:  new words" in text
    assert "reason 'done'" in text and "open thread" in text
    assert "body appended: a paragraph" in text
    assert "handover before: before" in text and "handover: after" in text
    assert replay.format_effects_for_judge(_full_effects(facts_added=[])) == (
        "(nothing written)"
    )


def test_render_transcript_uses_the_reviewers_own_renderer():
    text = replay.render_transcript([_user("remember I use tabs"), _answer("noted")])
    assert "remember I use tabs" in text and "noted" in text


def test_render_transcript_ignores_cut_settings_in_the_environment(monkeypatch):
    monkeypatch.setenv("ZRB_LLM_HOOK_TOOL_CALL_ARGS_CHARS", "50")
    monkeypatch.setenv("ZRB_LLM_HOOK_MEMORY_REVIEWER_TOOL_CALL_ARGS_CHARS", "50")
    content = "x" * 1500 + "TAILMARK"
    write = ModelResponse(
        parts=[ToolCallPart("Write", {"path": "a.md", "content": content}, "w1")]
    )
    done = ModelRequest(parts=[ToolReturnPart("Write", "ok", "w1")])
    text = replay.render_transcript([_user("save it"), write, done, _answer()])
    assert "TAILMARK" in text


def test_judge_cost_prices_the_usage_with_the_model_table():
    usage = {"input_tokens": 1000, "cache_read_tokens": 400, "output_tokens": 100}
    price = replay.PRICES["deepseek-v4-pro"]
    expected = (600 * price[0] + 400 * price[1] + 100 * price[2]) / 1e6
    assert replay.judge_cost(usage, "ollama:deepseek-v4-pro:cloud") == pytest.approx(
        expected
    )
    assert replay.judge_cost(usage, "mystery") is None


def _judged(turn_id, category, better, mapping, cost=0.01):
    expected = ["m1", "m2"]
    verdict = _verdict(better, x_missed=[1, 2])
    return {
        "id": turn_id,
        "category": category,
        "mapping": mapping,
        "verdict": verdict,
        "mapped": replay.map_verdict(verdict, mapping, expected),
        "judge": {"input_tokens": 10, "output_tokens": 5, "cost": cost},
    }


def test_summarize_judgements_counts_wins_means_and_cost_by_category():
    straight, swapped = {"X": "A", "Y": "B"}, {"X": "B", "Y": "A"}
    rows = [
        _judged("a", "chat", "X", straight),  # A wins
        _judged("b", "chat", "X", swapped),  # B wins
        _judged("c", "heavy", "tie", straight),
        {"id": "d", "category": "heavy", "error": "boom"},
    ]
    summary = replay.summarize_judgements(rows)
    assert (summary["a_wins"], summary["b_wins"], summary["ties"]) == (1, 1, 1)
    assert summary["turns"] == 3
    # X missed two things: that is A on two turns and B on one.
    assert summary["A"]["missed"] == pytest.approx(2 * 2 / 3, abs=1e-3)
    assert summary["B"]["missed"] == pytest.approx(2 / 3, abs=1e-3)
    # X's diary was fine and Y's was not: A was X on two turns of three.
    assert summary["A"]["diary_ok_rate"] == pytest.approx(2 / 3, abs=1e-3)
    assert summary["by_category"]["chat"]["a_wins"] == 1
    assert summary["by_category"]["chat"]["b_wins"] == 1
    assert summary["by_category"]["heavy"]["ties"] == 1
    assert summary["judge_cost"] == pytest.approx(0.03)
    assert summary["failed"] == [{"id": "d", "error": "boom"}]
    assert "A wins 1" in replay.format_judge_summary(summary, "a", "b")


def test_summarize_judgements_withholds_an_unpriced_cost():
    rows = [_judged("a", "chat", "X", {"X": "A", "Y": "B"}, cost=None)]
    assert replay.summarize_judgements(rows)["judge_cost"] is None


def test_judge_sees_the_values_of_every_changed_field_and_week_changes():
    effects = _full_effects()
    effects["facts_changed"] = [
        {
            "id": "f1",
            "kind": "fact",
            "fields": ["tags", "pin"],
            "claim_before": "c",
            "claim": "c",
            "before": {"tags": ["old"], "pin": False},
            "after": {"tags": ["new"], "pin": True},
        }
    ]
    effects["weeks_changed"] = ["2026-W51"]
    text = replay.format_effects_for_judge(effects)
    assert "tags before: ['old']" in text and "tags after:  ['new']" in text
    assert "pin before: False" in text and "pin after:  True" in text
    assert "2026-W51" in text


def test_render_transcript_bypasses_the_reviewers_per_hook_cut_keys(monkeypatch):
    from zrb.llm.engine.agent import hook_agent

    def cut_by_name(name):
        return {"tool_call_args_chars": 50} if name else {}

    monkeypatch.setattr(hook_agent, "_hook_env_cut", cut_by_name)
    content = "x" * 1500 + "TAILMARK"
    write = ModelResponse(
        parts=[ToolCallPart("Write", {"path": "a.md", "content": content}, "w1")]
    )
    done = ModelRequest(parts=[ToolReturnPart("Write", "ok", "w1")])
    text = replay.render_transcript([_user("save it"), write, done, _answer()])
    assert "TAILMARK" in text


def test_cmd_judge_refuses_an_out_inside_the_live_store(tmp_path, monkeypatch):
    store = tmp_path / "notes" / "memory-v1"
    (store / "facts").mkdir(parents=True)
    victim = store / "facts" / "user-preference.md"
    victim.write_text("keep me", encoding="utf-8")
    monkeypatch.setattr(replay, "real_store_dir", lambda: store)
    monkeypatch.setattr(replay, "real_notes_dir", lambda: tmp_path / "notes")
    monkeypatch.setattr(replay, "real_usage_dir", lambda: tmp_path / "usage")
    with pytest.raises(SystemExit, match="refusing --out"):
        replay.main(["judge", "a", "b", "--model", "m", "--out", str(victim)])
    assert victim.read_text(encoding="utf-8") == "keep me"
