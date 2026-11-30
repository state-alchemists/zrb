"""What the finish-nudge gate decides, and what it costs to decide it.

Two paths, tested apart because they cost different things: the promise check
runs on every Stop and calls no model, and the judge runs once behind it.
"""

import time

import pytest
from pydantic_ai.messages import (
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)

from zrb.llm.capabilities.hook.builtin.finish_nudge import promised_action
from zrb.llm.capabilities.hook.manager import HookManager


def _asked(text="Fix the parser and run its tests.") -> ModelRequest:
    return ModelRequest(parts=[UserPromptPart(content=text)])


def _said(text: str) -> ModelResponse:
    return ModelResponse(parts=[TextPart(content=text)])


def _wrote(path="a.py") -> list:
    return [
        ModelResponse(
            parts=[
                ToolCallPart(tool_name="Write", args={"path": path}, tool_call_id="1")
            ]
        ),
        ModelRequest(
            parts=[ToolReturnPart(tool_name="Write", content="ok", tool_call_id="1")]
        ),
    ]


@pytest.mark.asyncio
async def test_a_finished_turn_is_left_alone_and_the_judge_reads_the_job(
    gate, stop, blocked
):
    """The judge is handed the job, the answer and what the turn did."""
    with gate(report="done") as (seen, _):
        manager = HookManager(search_dirs=[])
        turn = [_asked(), *_wrote(), _said("The parser is fixed.")]
        results = await stop(manager, turn=turn, changed_paths=("a.py",), turn_id="t1")

    assert seen, "the judge ran"
    request = seen[0].event_data
    assert "Fix the parser and run its tests." in request
    assert "The parser is fixed." in request
    assert "Write(path=a.py)" in request
    assert "Files written through the file tools: a.py" in request
    assert blocked(results) == []


@pytest.mark.asyncio
async def test_an_unfinished_turn_is_nudged_once_and_only_once(gate, stop, blocked):
    """One block per turn: a judge that must insist twice has already lost."""
    with gate(report="unfinished — the parser tests were never run."):
        manager = HookManager(search_dirs=[])
        turn = [_asked(), _said("The parser is fixed.")]
        first = await stop(manager, turn=turn, turn_id="t1")
        second = await stop(manager, turn=turn, turn_id="t1", stop_hook_active=True)

    assert len(blocked(first)) == 1
    reason = blocked(first)[0].reason
    assert "the parser tests were never run" in reason
    assert "FINISH-NUDGE" in reason
    assert blocked(second) == []


@pytest.mark.asyncio
async def test_a_turn_with_no_job_to_finish_is_left_alone(gate, stop, blocked):
    """`not-mine` covers the question answered and the question asked."""
    with gate(report="not-mine"):
        manager = HookManager(search_dirs=[])
        results = await stop(
            manager, turn=[_asked(), _said("Which one do you want?")], turn_id="t1"
        )

    assert blocked(results) == []


@pytest.mark.asyncio
async def test_a_verdict_it_cannot_read_never_blocks(gate, stop, blocked):
    """A judge that cannot say the word has not judged."""
    with gate(report="It looks broadly fine to me."):
        manager = HookManager(search_dirs=[])
        results = await stop(manager, turn=[_asked(), _said("Done.")], turn_id="t1")

    assert blocked(results) == []


@pytest.mark.asyncio
async def test_a_failed_judge_never_blocks(gate, stop, blocked):
    with gate(report="", success=False):
        manager = HookManager(search_dirs=[])
        results = await stop(manager, turn=[_asked(), _said("Done.")], turn_id="t1")

    assert blocked(results) == []


@pytest.mark.asyncio
async def test_a_promise_with_no_tool_call_is_nudged_without_a_model(
    gate, stop, blocked
):
    """The cheapest catch, and the one the prompt alone has not prevented.

    The whole decision is lexical, so the judge must not run at all: this is the
    path that keeps working when the judge is out of time or failing.
    """
    with gate(report="done") as (seen, _):
        manager = HookManager(search_dirs=[])
        said = "I'll start with the two security regressions."
        turn = [_asked("Fix all ten findings."), _said(said)]
        results = await stop(manager, turn=turn, output=said)

    assert seen == [], "no model was called"
    assert len(blocked(results)) == 1
    assert "the two security regressions" in blocked(results)[0].reason


@pytest.mark.asyncio
async def test_a_promise_the_user_owns_is_not_a_nudge(gate, stop, blocked):
    """Waiting on a person is a finished turn, not an unfinished one."""
    with gate(report="done") as (seen, _):
        manager = HookManager(search_dirs=[])
        turn = [
            _asked("Should I go on?"),
            _said("Let me know if you want me to go on."),
        ]
        results = await stop(manager, turn=turn)

    assert seen, "the judge still ran"
    assert blocked(results) == []


def test_the_promise_check_reads_the_closing_sentence_only():
    """`Let me check` mid-answer is how an answer opens; the last line is the tell."""

    assert promised_action([_asked(), _said("Done. Now I'll update the docs.")]) == (
        "Now I'll update the docs."
    )
    assert promised_action([_asked(), _said("Let me check. It is fine.")]) is None
    assert promised_action([_asked(), _said("Fixed.")]) is None
    assert promised_action([_asked(), _said("Fixed:\n\n```diff\n+x = 1\n```")]) is None
    assert promised_action([]) is None


def test_a_promise_the_turn_then_acted_on_is_not_a_nudge():
    """Saying it and then doing it is not the failure: what is missing is the
    report, and that is the judge's question."""
    turn = [_asked(), _said("I'll run the tests now."), *_wrote("a.py")]
    assert promised_action(turn) is None
    # The same words with nothing after them are the failure this check exists for.
    assert promised_action([_asked(), _said("I'll run the tests now.")]) == (
        "I'll run the tests now."
    )


@pytest.mark.asyncio
async def test_a_delegated_sub_agents_run_is_skipped(gate, stop, blocked):
    with gate(report="unfinished — nothing was run.") as (seen, _):
        manager = HookManager(search_dirs=[])
        results = await stop(
            manager,
            turn=[_asked(), _said("I'll run the tests now.")],
            nested_run=True,
            turn_id="t1",
        )

    assert seen == []
    assert blocked(results) == []


@pytest.mark.asyncio
async def test_a_slow_judge_is_cancelled_and_the_turn_ends(gate, stop, blocked):
    """A judge out of time is not a verdict; the turn ends unjudged."""
    with gate(report="unfinished — late.", delay=5, timeout=1) as (seen, cancelled):
        manager = HookManager(search_dirs=[])
        started = time.monotonic()
        results = await stop(manager, turn=[_asked(), _said("Done.")], turn_id="t1")
        elapsed = time.monotonic() - started

    assert elapsed < 4
    assert seen
    assert cancelled
    assert blocked(results) == []


@pytest.mark.asyncio
async def test_the_gate_is_registered_by_the_manager_only_while_it_is_on(
    gate, stop, blocked
):
    """On by default is a default, not a fact: one setting turns it off.

    The promise path needs no model, so registration is what this test sees: the
    same promising turn is nudged with the gate on and left alone with it off.
    """
    turn = [_asked(), _said("I'll run the tests now.")]

    with gate(enabled=False):
        manager = HookManager(search_dirs=[])
        off = await stop(manager, turn=turn, turn_id="t1")

    with gate(enabled=True):
        manager = HookManager(search_dirs=[])
        on = await stop(manager, turn=turn, turn_id="t1")

    assert blocked(off) == []
    assert len(blocked(on)) == 1
