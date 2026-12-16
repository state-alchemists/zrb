"""Test the memory-reviewer replay harness: turn splitting and the store diff.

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

from zrb.llm.contracts.memory.model import Diary, Fact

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


def test_diff_keeps_before_and_after_values_of_changed_fields():
    def state(**fact):
        base = {
            "claim": "c",
            "kind": "fact",
            "status": "active",
            "pin": False,
            "tags": [],
            "applies_when": "",
            "reason": "",
            "handover": "",
            "source": "",
            "updated": "t1",
            "retired_on": "",
            "retired_by": "",
            "body": "",
        }
        return {"facts": {"f": {**base, **fact}}, "diary": {}, "week": {}}

    effects = replay.diff_store_states(state(), state(tags=["x"], updated="t2"))
    change = effects["facts_changed"][0]
    assert change["before"] == {"tags": []} and change["after"] == {"tags": ["x"]}
