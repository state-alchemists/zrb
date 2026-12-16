"""Test the memory-reviewer replay harness: turn splitting, pricing, store diff.

The script is loaded by path because ``scripts/`` is outside the project
Python path; registration in ``sys.modules`` is required by its dataclasses.
"""

import argparse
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

from zrb.llm.contracts.memory.model import Diary, Fact

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
_SPEC = importlib.util.spec_from_file_location(
    "memory_reviewer_replay", REPO_ROOT / "scripts" / "memory_reviewer_replay.py"
)
assert _SPEC is not None and _SPEC.loader is not None
replay = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = replay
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


# --- turn splitting ----------------------------------------------------------


def test_split_turns_cuts_at_real_prompts_and_ends_on_last_response():
    messages = [
        _user("first"),
        _call(),
        _ret(),
        _answer(),
        _ret(),  # a trailing return the turn did not need
        _user("second"),
        _answer(),
    ]
    turns = replay.split_turns(messages)
    assert [(t.start, t.end, t.prompt) for t in turns] == [
        (0, 4, "first"),
        (5, 7, "second"),
    ]
    assert turns[0].tool_calls == 1
    assert turns[1].tool_calls == 0


def test_split_turns_keeps_injected_prompts_inside_their_turn():
    messages = [
        _user("# SYSTEM: Automated Context Restoration"),
        _user("real"),
        _call(),
        _user("[SYSTEM FINISH-NUDGE] keep going"),
        _answer(),
    ]
    turns = replay.split_turns(messages)
    assert [(t.start, t.end) for t in turns] == [(1, 5)]


def test_split_turns_reads_the_person_behind_the_recall_and_live_context():
    wrapped = (
        "Stored claims this prompt may be reaching for (recalled):\nEach line is a pointer.\n"
        "some-claim — text\n\nwhat the person typed\n\n<live-context>\n- Time\n"
    )
    assert replay.prompt_text(wrapped) == "what the person typed"
    turns = replay.split_turns([_user(wrapped), _answer()])
    assert turns[0].prompt == "what the person typed"


def test_split_turns_drops_a_turn_that_never_answered():
    assert replay.split_turns([_user("hi"), _call()]) == []


def test_final_result_call_counts_as_an_answer_and_not_as_a_tool_call():
    messages = [_user("hi"), _call("final_result")]
    turns = replay.split_turns(messages)
    assert [(t.start, t.end, t.tool_calls) for t in turns] == [(0, 2, 0)]


def test_slash_commands_and_huge_turns_are_not_sampleable():
    ok = replay.Turn(0, 4, "hello", 1)
    assert replay.is_sampleable(ok, 10)
    assert not replay.is_sampleable(replay.Turn(0, 4, "/save", 1), 10)
    assert not replay.is_sampleable(replay.Turn(0, 40, "hello", 1), 10)


def test_turn_hash_survives_a_json_round_trip_and_tracks_content():
    from pydantic_ai.messages import ModelMessagesTypeAdapter
    from pydantic_core import to_jsonable_python

    a = [_user("a"), _answer()]
    again = ModelMessagesTypeAdapter.validate_python(to_jsonable_python(a))
    assert replay.turn_hash(a) == replay.turn_hash(again)
    assert replay.turn_hash(a) != replay.turn_hash([_user("b"), _answer()])


@pytest.mark.parametrize(
    "calls, name", [(0, "chat"), (1, "light"), (5, "light"), (6, "heavy")]
)
def test_category_of(calls, name):
    assert replay.category_of(calls) == name


def test_select_turns_is_deterministic_and_stratified():
    candidates = [
        {"id": f"s{i}__{j}", "session": f"s{i}", "category": cat}
        for i in range(10)
        for j, cat in enumerate(("chat", "light", "heavy"))
    ]
    first = replay.select_turns(candidates, 10, seed=1, per_session_cap=2)
    again = replay.select_turns(candidates, 10, seed=1, per_session_cap=2)
    assert first == again
    assert len(first) == 10
    cats = [c["category"] for c in first]
    assert {"chat", "light", "heavy"} <= set(cats)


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


# --- store diff --------------------------------------------------------------


def _write_store(root: Path, facts: list[Fact], diaries: list[Diary]) -> None:
    for folder, entries in (("facts", facts), ("diary", diaries)):
        (root / folder).mkdir(parents=True)
        for entry in entries:
            (root / folder / f"{entry.id}.md").write_text(entry.to_markdown())


def test_diff_store_states_reports_fact_and_diary_effects(tmp_path):
    before_dir, after_dir = tmp_path / "before", tmp_path / "after"
    _write_store(
        before_dir,
        [
            Fact(id="keep", claim="Stays."),
            Fact(id="edit", claim="Old claim."),
            Fact(id="close", claim="Open loop.", kind="loop"),
        ],
        [Diary(id="2026-12-16", claim="A day.", body="Morning.\n")],
    )
    _write_store(
        after_dir,
        [
            Fact(id="keep", claim="Stays."),
            Fact(id="edit", claim="New claim."),
            Fact(
                id="close",
                claim="Open loop.",
                kind="loop",
                status="retired",
                reason="done",
            ),
            Fact(id="new", claim="Fresh."),
        ],
        [
            Diary(
                id="2026-12-16",
                claim="A day.",
                handover="Next.",
                body="Morning.\nNoon.\n",
            )
        ],
    )
    effects = replay.diff_store_states(
        replay.load_store_state(before_dir), replay.load_store_state(after_dir)
    )
    assert [f["id"] for f in effects["facts_added"]] == ["new"]
    assert [(f["id"], f["fields"]) for f in effects["facts_changed"]] == [
        ("edit", ["claim"])
    ]
    assert [(f["id"], f["reason"]) for f in effects["facts_forgotten"]] == [
        ("close", "done")
    ]
    (day,) = effects["diary"]
    assert day["body"] == {"mode": "appended", "text": "Noon."}
    assert day["handover"] == "Next."
    assert replay.count_writes(effects) == 4
    assert replay.written_fact_ids(effects) == ["edit", "forget:close", "new"]


def test_diff_store_states_names_a_rewritten_day_and_a_created_one(tmp_path):
    before_dir, after_dir = tmp_path / "before", tmp_path / "after"
    _write_store(before_dir, [], [Diary(id="2026-12-15", claim="Day.", body="Old.")])
    _write_store(
        after_dir,
        [],
        [
            Diary(id="2026-12-15", claim="Day.", body="Rewritten whole."),
            Diary(id="2026-12-16", claim="New day.", body="Hello."),
        ],
    )
    effects = replay.diff_store_states(
        replay.load_store_state(before_dir), replay.load_store_state(after_dir)
    )
    by_day = {d["day"]: d for d in effects["diary"]}
    assert by_day["2026-12-15"]["body"]["mode"] == "rewritten"
    assert by_day["2026-12-16"]["action"] == "created"


def test_an_unchanged_store_has_no_effects(tmp_path):
    _write_store(tmp_path, [Fact(id="a", claim="A.")], [])
    state = replay.load_store_state(tmp_path)
    effects = replay.diff_store_states(state, state)
    assert replay.count_writes(effects) == 0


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


# --- isolation of the reviewer's reads -----------------------------------------


def test_assert_unreadable_refuses_a_work_dir_inside_a_read_root(tmp_path):
    work = tmp_path / "run" / "work" / "replay-x"
    work.mkdir(parents=True)
    with pytest.raises(SystemExit, match="can Read"):
        replay.assert_unreadable(work, [str(tmp_path)])


def test_assert_unreadable_allows_a_work_dir_outside_every_read_root(tmp_path):
    work = tmp_path / "run" / "work"
    work.mkdir(parents=True)
    elsewhere = tmp_path / "checkout"
    elsewhere.mkdir()
    replay.assert_unreadable(work, [str(elsewhere)])
    replay.assert_unreadable(work, ())


# --- timeouts --------------------------------------------------------------------


def test_replay_turn_reports_a_worker_timeout_as_timed_out(tmp_path, monkeypatch):
    import subprocess

    def expire(command, **kwargs):
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    monkeypatch.setattr(replay, "load_turn_messages", lambda path, entry: [])
    monkeypatch.setattr(
        replay,
        "turn_clock",
        lambda messages, clock, anchor: {"turn_started_at": "", "turn_ended_at": ""},
    )
    monkeypatch.setattr(replay.subprocess, "run", expire)
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    (tmp_path / "run" / "work").mkdir(parents=True)
    entry = {
        "id": "turn-1",
        "session": "s",
        "category": "chat",
        "tool_calls": 0,
        "prompt_preview": "",
    }
    options = {
        "env": {},
        "clock": "now",
        "anchor": None,
        "model": "",
        "prompt": "",
        "timeout": 1,
        "keep_stores": False,
        "cwd": None,
    }
    result = replay.replay_turn(
        entry, tmp_path / "m.json", tmp_path / "run", snapshot, options
    )
    assert result["timed_out"] is True
    assert result["ok"] is False
    assert "timed out" in result["error"]
    assert replay.summarize([result])["timed_out"] == 1


# --- the run directory stays apart from production ------------------------------


@pytest.mark.parametrize("out", ["notes/memory-v1/replay", "notes", "."])
def test_assert_out_apart_refuses_a_run_dir_sharing_a_tree_with_the_store(
    tmp_path, out
):
    store = tmp_path / "notes" / "memory-v1"
    store.mkdir(parents=True)
    with pytest.raises(SystemExit, match="refusing --out"):
        replay.assert_out_apart(tmp_path / out, [store])


def test_assert_out_apart_allows_a_separate_run_dir(tmp_path):
    store = tmp_path / "notes" / "memory-v1"
    store.mkdir(parents=True)
    replay.assert_out_apart(tmp_path / "runs" / "base", [store, tmp_path / "usage"])


# --- compare flags every memory effect ------------------------------------------


def _effects(diary_text: str = "", tags: tuple = ()) -> dict:
    return {
        "facts_added": [{"id": "f", "kind": "fact", "claim": "c", "tags": list(tags)}],
        "facts_changed": [],
        "facts_forgotten": [],
        "diary": (
            [{"day": "2026-12-16", "action": "changed", "body": diary_text}]
            if diary_text
            else []
        ),
        "weeks_changed": [],
    }


def _write_run(run_dir: Path, effects: dict) -> None:
    run_dir.mkdir()
    (run_dir / "summary.json").write_text("{}", encoding="utf-8")
    row = {
        "id": "t",
        "category": "chat",
        "prompt_preview": "",
        "ok": True,
        "timed_out": False,
        "requests": 1,
        "input_tokens": 0,
        "cache_read_tokens": 0,
        "uncached_tokens": 0,
        "output_tokens": 0,
        "reasoning_tokens": 0,
        "cost": 0.0,
        "rows": [],
        "effects": effects,
        "writes": 1,
        "diary_touched": bool(effects["diary"]),
        "skipped": False,
        "wall_s": 0.0,
    }
    (run_dir / "results.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")


@pytest.mark.parametrize(
    "b", [_effects(diary_text="a paragraph"), _effects(tags=("new",))]
)
def test_compare_flags_a_turn_whose_diary_or_fact_fields_differ(tmp_path, capsys, b):
    _write_run(tmp_path / "a", _effects())
    _write_run(tmp_path / "b", b)
    args = argparse.Namespace(
        run_a=str(tmp_path / "a"), run_b=str(tmp_path / "b"), all=False
    )
    replay.cmd_compare(args)
    assert "other effects differ" in capsys.readouterr().out


def test_effects_differ_is_false_for_equal_effects():
    assert not replay.effects_differ(_effects(), _effects())


def test_replay_turn_replaces_a_store_an_earlier_run_kept(tmp_path, monkeypatch):
    run_dir = tmp_path / "run"
    (run_dir / "work").mkdir(parents=True)
    stale = run_dir / "stores" / "turn-1"
    stale.mkdir(parents=True)
    (stale / "stale.md").write_text("old", encoding="utf-8")
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    (snapshot / "fresh.md").write_text("new", encoding="utf-8")

    def finish(command, **kwargs):
        work = Path(command[command.index("--work") + 1])
        (work / "outcome.json").write_text(
            json.dumps(
                {"success": True, "output": "skip", "timed_out": False, "tool_calls": 0}
            ),
            encoding="utf-8",
        )
        return replay.subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(replay, "load_turn_messages", lambda path, entry: [])
    monkeypatch.setattr(
        replay,
        "turn_clock",
        lambda messages, clock, anchor: {"turn_started_at": "", "turn_ended_at": ""},
    )
    monkeypatch.setattr(replay.subprocess, "run", finish)
    entry = {
        "id": "turn-1",
        "session": "s",
        "category": "chat",
        "tool_calls": 0,
        "prompt_preview": "",
    }
    options = {
        "env": {},
        "clock": "now",
        "anchor": None,
        "model": "",
        "prompt": "",
        "timeout": 1,
        "keep_stores": True,
        "cwd": None,
    }
    result = replay.replay_turn(entry, tmp_path / "m.json", run_dir, snapshot, options)
    assert result["ok"] is True, result.get("error")
    assert (stale / "fresh.md").exists()
    assert not (stale / "stale.md").exists()


def test_price_for_uses_a_custom_price_given_for_the_qualified_name(monkeypatch):
    monkeypatch.setitem(replay.PRICES, "openai:gpt-4o", (1.0, 0.5, 2.0))
    assert replay.price_for("openai:gpt-4o") == (1.0, 0.5, 2.0)


def test_absolute_pythonpath_resolves_each_entry(tmp_path, monkeypatch):
    import os

    monkeypatch.chdir(tmp_path)
    joined = os.pathsep.join(["src", "/abs/lib"])
    expected = os.pathsep.join([str(tmp_path / "src"), "/abs/lib"])
    assert replay.absolute_pythonpath(joined) == expected
    assert replay.absolute_pythonpath("") == ""


# --- a rewrite that changed only the timestamp ---------------------------------


def _fact_state(**changes) -> dict:
    fact = {
        "claim": "c",
        "kind": "fact",
        "status": "active",
        "pin": False,
        "tags": [],
        "applies_when": "",
        "reason": "",
        "handover": "",
        "source": "",
        "updated": "2026-12-15T00:00:00",
        "retired_on": "",
        "retired_by": "",
        "body": "",
    }
    return {"facts": {"f": {**fact, **changes}}, "diary": {}, "week": {}}


def test_diff_reports_a_timestamp_only_rewrite_as_touched_not_a_write():
    after = _fact_state(updated="2026-12-16T00:00:00")
    effects = replay.diff_store_states(_fact_state(), after)
    assert effects["facts_touched"] == ["f"]
    assert effects["facts_changed"] == []
    assert replay.count_writes(effects) == 0
    assert replay.count_touched(effects) == 1


def test_diff_reports_a_source_change_as_a_changed_field():
    after = _fact_state(source="user", updated="2026-12-16T00:00:00")
    effects = replay.diff_store_states(_fact_state(), after)
    assert effects["facts_changed"][0]["fields"] == ["source"]
    assert effects["facts_touched"] == []
