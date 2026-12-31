"""The free checks before the judge: gaps the turn's own record settles.

An unread background command, an open todo and a claim of verification with no
tool call behind it are read off the turn without a model. A tripped check
nudges with its own message and the judge is not asked; each check blocks a
turn once, so the judge still reads the answer that follows.
"""

import pytest
from pydantic_ai.messages import (
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)

from zrb.llm.capabilities.hook.builtin import finish_nudge_checks
from zrb.llm.capabilities.hook.builtin.finish_nudge_checks import find_turn_gaps
from zrb.llm.capabilities.hook.manager import HookManager

_STARTED = "Started background process. Handle: calm-fox-7. Call MonitorProcess."


def _asked(text: str = "Run the suite and report.") -> ModelRequest:
    return ModelRequest(parts=[UserPromptPart(content=text)])


def _said(text: str) -> ModelResponse:
    return ModelResponse(parts=[TextPart(content=text)])


def _call(name: str, args: dict, call_id: str, content: str = "ok") -> list:
    return [
        ModelResponse(
            parts=[ToolCallPart(tool_name=name, args=args, tool_call_id=call_id)]
        ),
        ModelRequest(
            parts=[
                ToolReturnPart(tool_name=name, content=content, tool_call_id=call_id)
            ]
        ),
    ]


def _started(handle_text: str = _STARTED) -> list:
    return _call("Shell", {"command": "pytest", "background": True}, "s1", handle_text)


@pytest.fixture(autouse=True)
def _nothing_unread_or_open(monkeypatch):
    """No background handle is unread and no todo is open, unless a test says."""
    monkeypatch.setattr(
        finish_nudge_checks, "list_unread_background_handles", lambda: []
    )
    monkeypatch.setattr(finish_nudge_checks, "list_open_todos", lambda: [])
    monkeypatch.setattr(
        "zrb.llm.capabilities.hook.builtin.finish_nudge.has_in_flight_work",
        lambda: False,
    )


@pytest.mark.asyncio
async def test_an_unread_background_command_nudges_without_the_judge(
    gate, stop, blocked, monkeypatch
):
    monkeypatch.setattr(
        finish_nudge_checks, "list_unread_background_handles", lambda: ["calm-fox-7"]
    )
    with gate(report="done") as (seen, _):
        manager = HookManager(search_dirs=[])
        turn = [_asked(), *_started(), _said("Suite started, all good.")]
        results = await stop(manager, turn=turn, turn_id="t1")

    assert seen == [], "the judge was not asked"
    reasons = [r.reason for r in blocked(results)]
    assert len(reasons) == 1
    assert "[SYSTEM FINISH-NUDGE]" in reasons[0]
    assert "'calm-fox-7'" in reasons[0] and "MonitorProcess" in reasons[0]


def test_a_background_command_the_turn_monitored_is_not_unread(monkeypatch):
    monkeypatch.setattr(
        finish_nudge_checks, "list_unread_background_handles", lambda: ["calm-fox-7"]
    )
    monitored = _call(
        "MonitorProcess", {"handle": "calm-fox-7", "wait": 0}, "m1", "Status: running"
    )
    turn = [_asked(), *_started(), *monitored, _said("Still running.")]

    assert find_turn_gaps({"turn": turn}) == []


def test_an_unread_handle_from_another_turn_is_not_this_turns_gap(monkeypatch):
    monkeypatch.setattr(
        finish_nudge_checks, "list_unread_background_handles", lambda: ["old-owl-2"]
    )
    turn = [_asked(), *_started(), _said("Suite started.")]

    assert find_turn_gaps({"turn": turn}) == []


def test_a_turn_that_ends_on_a_question_is_not_held_to_unread_work(monkeypatch):
    monkeypatch.setattr(
        finish_nudge_checks, "list_unread_background_handles", lambda: ["calm-fox-7"]
    )
    monkeypatch.setattr(finish_nudge_checks, "list_open_todos", lambda: ["Deploy"])
    turn = [
        _asked(),
        *_started(),
        *_call("TodoWrite", {"todos": []}, "t1"),
        _said("Should I deploy now?"),
    ]

    assert find_turn_gaps({"turn": turn, "output": "Should I deploy now?"}) == []


@pytest.mark.asyncio
async def test_an_open_todo_nudges_without_the_judge(gate, stop, blocked, monkeypatch):
    monkeypatch.setattr(
        finish_nudge_checks, "list_open_todos", lambda: ["Write docs", "Run ratchet"]
    )
    with gate(report="done") as (seen, _):
        manager = HookManager(search_dirs=[])
        turn = [
            _asked(),
            *_call("TodoWrite", {"todos": []}, "t1"),
            _said("Finished."),
        ]
        results = await stop(manager, turn=turn, turn_id="t1")

    assert seen == []
    reason = blocked(results)[0].reason
    assert "Write docs; Run ratchet" in reason and "TodoWrite" in reason


def test_a_todo_left_from_an_earlier_turn_is_not_this_turns_gap(monkeypatch):
    monkeypatch.setattr(finish_nudge_checks, "list_open_todos", lambda: ["Write docs"])
    turn = [_asked(), _said("Here is the answer.")]

    assert find_turn_gaps({"turn": turn}) == []


def test_a_finished_todo_list_passes():
    turn = [_asked(), *_call("TodoWrite", {"todos": []}, "t1"), _said("Finished.")]

    assert find_turn_gaps({"turn": turn}) == []


def test_many_open_todos_are_named_up_to_a_cap(monkeypatch):
    monkeypatch.setattr(
        finish_nudge_checks, "list_open_todos", lambda: [f"item {i}" for i in range(8)]
    )
    turn = [_asked(), *_call("TodoWrite", {"todos": []}, "t1"), _said("Done.")]

    (gap,) = find_turn_gaps({"turn": turn})

    assert "item 4" in gap and "item 5" not in gap and "and 3 more" in gap


def test_a_todo_waiting_on_the_user_is_not_sent_to_a_watcher(monkeypatch):
    """A person is not a process: an item waiting on their word has no watcher.

    Told only that an outside wait "needs a background command watching it", a
    turn invents one for an item that only the user can close.
    """
    monkeypatch.setattr(
        finish_nudge_checks, "list_open_todos", lambda: ["Wait for Go's verdict"]
    )
    turn = [_asked(), *_call("TodoWrite", {"todos": []}, "t1"), _said("Done.")]

    (gap,) = find_turn_gaps({"turn": turn})

    assert "waiting on the user's word" in gap and "`cancelled`" in gap


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "answer",
    [
        "All tests pass now.",
        "I ran the suite and the build is green.",
        "I've verified the fix works.",
        "The change was merged to main.",
        "Everything is all green.",
    ],
)
async def test_a_claim_with_no_tool_call_nudges_without_the_judge(
    gate, stop, blocked, answer
):
    with gate(report="done") as (seen, _):
        manager = HookManager(search_dirs=[])
        results = await stop(
            manager, turn=[_asked(), _said(answer)], output=answer, turn_id="t1"
        )

    assert seen == []
    assert "called no tool" in blocked(results)[0].reason


@pytest.mark.parametrize(
    "answer",
    [
        "I could not run the tests here.",
        "The tests didn't pass before, so I changed the parser.",
        "Run the tests to confirm they pass.",
        "If the tests pass, push the branch.",
        "Do the tests pass for you?",
        "Earlier the tests passed on CI.",
        "```\nall tests pass\n```",
        "> all tests pass",
        "The `tests pass` flag is documented.",
        "The parser is fixed.",
    ],
)
def test_hedged_quoted_and_unrelated_sentences_are_not_claims(answer):
    assert find_turn_gaps({"turn": [_asked(), _said(answer)], "output": answer}) == []


@pytest.mark.parametrize("tool", ["Shell", "Read", "Grep", "RunZrbTask"])
def test_a_claim_backed_by_an_evidence_tool_call_passes(tool):
    turn = [_asked(), *_call(tool, {}, "c1"), _said("All tests pass.")]

    assert find_turn_gaps({"turn": turn, "output": "All tests pass."}) == []


def test_a_claim_with_only_bookkeeping_calls_is_unbacked():
    turn = [_asked(), *_call("Write", {"path": "a.py"}, "c1"), _said("Tests pass.")]

    assert len(find_turn_gaps({"turn": turn, "output": "Tests pass."})) == 1


def test_the_answer_falls_back_to_the_last_reply_when_output_is_absent():
    turn = [_asked(), _said("All tests pass.")]

    assert len(find_turn_gaps({"turn": turn})) == 1


def test_a_turn_with_no_messages_has_no_gaps():
    assert find_turn_gaps({"turn": []}) == []
    assert find_turn_gaps({}) == []


@pytest.mark.asyncio
async def test_two_gaps_share_one_nudge(gate, stop, blocked, monkeypatch):
    monkeypatch.setattr(finish_nudge_checks, "list_open_todos", lambda: ["Docs"])
    with gate(report="done") as (seen, _):
        manager = HookManager(search_dirs=[])
        turn = [
            _asked(),
            *_call("TodoWrite", {"todos": []}, "t1"),
            _said("Tests pass."),
        ]
        results = await stop(manager, turn=turn, output="Tests pass.", turn_id="t1")

    reason = blocked(results)[0].reason
    assert "todo list" in reason and "called no tool" in reason
    assert len(blocked(results)) == 1


@pytest.mark.asyncio
async def test_the_checks_block_a_turn_once_and_the_judge_still_reads_the_next_answer(
    gate, stop, blocked
):
    """The free nudge and the judge's nudge are separate budgets, one each."""
    with gate(report=["unfinished — the parser tests never ran.", "done"]) as (seen, _):
        manager = HookManager(search_dirs=[])
        turn = [_asked(), _said("All tests pass.")]
        first = await stop(manager, turn=turn, output="All tests pass.", turn_id="t1")
        second = await stop(manager, turn=turn, output="All tests pass.", turn_id="t1")
        third = await stop(manager, turn=turn, output="All tests pass.", turn_id="t1")
        fourth = await stop(manager, turn=turn, output="All tests pass.", turn_id="t1")

    assert "called no tool" in blocked(first)[0].reason
    assert (
        "never ran" in blocked(second)[0].reason
    ), "the judge ran after the free nudge"
    assert blocked(third) == [] and blocked(fourth) == [], "no turn loops"
    assert len(seen) == 1, "the judge ran once, on the second Stop"


@pytest.mark.asyncio
async def test_a_new_turn_gets_its_own_free_nudge(gate, stop, blocked):
    with gate(report="done"):
        manager = HookManager(search_dirs=[])
        turn = [_asked(), _said("All tests pass.")]
        first = await stop(manager, turn=turn, output="All tests pass.", turn_id="t1")
        other = await stop(manager, turn=turn, output="All tests pass.", turn_id="t2")

    assert len(blocked(first)) == 1 and len(blocked(other)) == 1


@pytest.mark.asyncio
async def test_a_clean_turn_still_goes_to_the_judge(gate, stop, blocked):
    with gate(report="done") as (seen, _):
        manager = HookManager(search_dirs=[])
        results = await stop(
            manager, turn=[_asked(), _said("The parser is fixed.")], turn_id="t1"
        )

    assert len(seen) == 1 and blocked(results) == []


@pytest.mark.asyncio
async def test_work_in_flight_still_passes_before_the_checks(gate, stop, blocked):
    """Waiting is not unfinished: the in-flight pass sits ahead of every check."""
    with gate(report="done") as (seen, _):
        manager = HookManager(search_dirs=[])
        results = await stop(
            manager,
            turn=[_asked(), _said("All tests pass.")],
            output="All tests pass.",
            turn_id="t1",
            queued_message=True,
        )

    assert seen == [] and blocked(results) == []


def test_a_text_free_turn_has_no_answer_to_check():
    turn = [_asked(), *_call("Read", {"path": "a.py"}, "r1")]

    assert find_turn_gaps({"turn": turn}) == []


def test_a_monitor_call_with_unreadable_arguments_is_not_a_read(monkeypatch):
    monkeypatch.setattr(
        finish_nudge_checks, "list_unread_background_handles", lambda: ["calm-fox-7"]
    )
    broken = ModelResponse(
        parts=[
            ToolCallPart(tool_name="MonitorProcess", args="{oops", tool_call_id="m1")
        ]
    )
    turn = [_asked(), *_started(), broken, _said("Suite started.")]

    assert len(find_turn_gaps({"turn": turn})) == 1
