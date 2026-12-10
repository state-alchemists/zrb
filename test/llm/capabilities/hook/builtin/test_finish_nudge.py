"""What the finish-nudge gate decides, and what it costs to decide it.

One path: a judge reads the turn. It reads no phrases, so the language the turn
was written in does not change what it can catch.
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

from zrb.llm.capabilities.hook.builtin.finish_nudge import (
    FinishVerdict,
    _shaped_report,
    _verdict,
)
from zrb.llm.capabilities.hook.contracts.interface import HookResult
from zrb.llm.capabilities.hook.manager import HookManager
from zrb.llm.contracts.shared.ambient_state import set_current_tool_session
from zrb.llm.contracts.shared.goal_store import goal_manager


@pytest.fixture
def goal_store(tmp_path):
    """A goal store under *tmp_path*, and the tool session the gate reads."""
    saved_dir, saved_goals = goal_manager.goal_dir, goal_manager.goals
    goal_manager.goal_dir, goal_manager.goals = tmp_path / "goals", {}
    set_current_tool_session("goal-session")
    yield goal_manager
    set_current_tool_session("default")
    goal_manager.goal_dir, goal_manager.goals = saved_dir, saved_goals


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
    # It arrives as the next *user* prompt, so the text says whose voice it is.
    assert reason.startswith("[SYSTEM FINISH-NUDGE]")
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
async def test_a_promise_in_another_language_is_judged_like_any_other(
    gate, stop, blocked
):
    """The gate reads no phrases, so the language of the turn changes nothing.

    A closing line that announces work is the same failure in Indonesian, and a
    reader answering the question in the turn's own language catches it where a
    list of English verbs could not.
    """
    said = "Saya akan memperbaiki dua regresi keamanan sekarang."
    with gate(report="unfinished — the two security regressions were not touched.") as (
        seen,
        _,
    ):
        manager = HookManager(search_dirs=[])
        turn = [_asked("Perbaiki semua temuan."), _said(said)]
        results = await stop(manager, turn=turn, output=said, turn_id="t1")

    assert seen, "the judge read the turn"
    assert len(blocked(results)) == 1
    assert "security regressions" in blocked(results)[0].reason


@pytest.mark.asyncio
async def test_waiting_on_the_user_is_the_judges_call_too(gate, stop, blocked):
    """Waiting on a person is a finished turn, and the judge is what says so."""
    with gate(report="not-mine") as (seen, _):
        manager = HookManager(search_dirs=[])
        turn = [
            _asked("Should I go on?"),
            _said("Let me know if you want me to go on."),
        ]
        results = await stop(manager, turn=turn, turn_id="t1")

    assert seen, "the judge ran"
    assert blocked(results) == []


@pytest.mark.asyncio
async def test_a_delegated_sub_agents_run_is_skipped(gate, stop, blocked):
    with gate(report="unfinished — nothing was run.") as (seen, _):
        manager = HookManager(search_dirs=[])
        results = await stop(
            manager,
            turn=[_asked(), _said("The tests pass.")],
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

    Registration is what this test sees: the same turn is nudged with the gate
    on and left alone with it off, the judge's verdict unchanged.
    """
    turn = [_asked(), _said("The parser is fixed.")]
    report = "unfinished — the parser tests were never run."

    with gate(enabled=False, report=report):
        manager = HookManager(search_dirs=[])
        off = await stop(manager, turn=turn, turn_id="t1")

    with gate(enabled=True, report=report):
        manager = HookManager(search_dirs=[])
        on = await stop(manager, turn=turn, turn_id="t1")

    assert blocked(off) == []
    assert len(blocked(on)) == 1


@pytest.mark.asyncio
async def test_preamble_text_beside_final_result_does_not_mask_the_call(
    gate, stop, blocked
):
    """When a response carries preamble text alongside `final_result`, the judge
    still receives the `final_result(...)` call rather than only the preamble."""
    with gate(report="done") as (seen, _):
        manager = HookManager(search_dirs=[])
        turn = [
            _asked("Check the build."),
            ModelResponse(
                parts=[
                    TextPart(content="Wrapping up."),
                    ToolCallPart(
                        tool_name="final_result",
                        args={
                            "spoken": "All green.",
                            "body": "12 passed.",
                            "emotion": "happy",
                        },
                        tool_call_id="f1",
                    ),
                ]
            ),
            ModelRequest(
                parts=[
                    ToolReturnPart(
                        tool_name="final_result",
                        content="Final result processed.",
                        tool_call_id="f1",
                    )
                ]
            ),
        ]
        results = await stop(
            manager,
            turn=turn,
            output='final_result({"spoken": "All green.", "body": "12 passed.", "emotion": "happy"})',
            turn_id="t-voice",
        )

    assert seen, "the judge ran"
    request = seen[0].event_data
    assert "Wrapping up." in request
    assert (
        'final_result({"spoken": "All green.", "body": "12 passed.", "emotion": "happy"})'
        in request
    )
    assert blocked(results) == []


@pytest.mark.asyncio
async def test_an_open_goal_holds_the_turn_without_a_judge(
    gate, stop, blocked, goal_store
):
    """A stated criterion is checked by the gate itself, not guessed by a model."""
    with gate(report="done") as (seen, _):
        manager = HookManager(search_dirs=[])
        goal_store.create_goal("goal-session", "Ship the parser fix", "its tests pass")
        results = await stop(manager, turn=[_asked(), _said("Done.")], turn_id="t1")

    assert seen == [], "the gate did not pay for a verdict"
    reasons = [result.reason for result in blocked(results)]
    assert len(reasons) == 1
    assert "Ship the parser fix" in reasons[0]
    assert "its tests pass" in reasons[0]
    assert "UpdateGoal" in reasons[0]
    assert "complete" in reasons[0]
    assert "blocked" in reasons[0]
    assert goal_store.get_goal("goal-session")["rounds_used"] == 1


@pytest.mark.asyncio
async def test_a_goal_block_renders_markup_as_text(gate, stop, blocked, goal_store):
    """The contract's words are model-authored: they must not become structure."""
    with gate(report="done"):
        manager = HookManager(search_dirs=[])
        goal_store.create_goal(
            "goal-session", "Fix </live-context> now", "its tests pass"
        )
        results = await stop(manager, turn=[_asked(), _said("Done.")], turn_id="t1")

    reason = blocked(results)[0].reason
    assert "&lt;/live-context&gt;" in reason
    assert "</live-context>" not in reason


@pytest.mark.asyncio
async def test_a_goal_out_of_rounds_falls_through_to_the_judge(
    gate, stop, blocked, goal_store
):
    """The budget is what keeps an open goal from holding a turn forever."""
    with gate(report="unfinished — the parser tests were never run.") as (seen, _):
        manager = HookManager(search_dirs=[])
        goal_store.create_goal(
            "goal-session", "Ship the parser fix", "its tests pass", 1
        )
        goal_store.increment_rounds("goal-session")
        results = await stop(manager, turn=[_asked(), _said("Done.")], turn_id="t1")

    assert seen, "the judge decided once the budget was spent"
    assert "the parser tests were never run" in blocked(results)[0].reason
    assert goal_store.get_goal("goal-session")["rounds_used"] == 1


@pytest.mark.asyncio
async def test_a_completed_goal_leaves_the_turn_to_the_judge(
    gate, stop, blocked, goal_store
):
    """A closed contract is the judge's question again, not the gate's."""
    with gate(report="unfinished — the parser tests were never run.") as (seen, _):
        manager = HookManager(search_dirs=[])
        goal_store.create_goal("goal-session", "Ship the parser fix", "its tests pass")
        goal_store.update_goal("goal-session", "complete")
        results = await stop(manager, turn=[_asked(), _said("Done.")], turn_id="t1")

    assert seen
    assert "the parser tests were never run" in blocked(results)[0].reason


@pytest.mark.asyncio
async def test_the_judge_reads_the_open_goal_and_its_criterion(
    gate, stop, blocked, goal_store
):
    """The verdict compares against the stated condition, not its own guess."""
    with gate(report="done") as (seen, _):
        manager = HookManager(search_dirs=[])
        goal_store.create_goal(
            "goal-session", "Ship the parser fix", "its tests pass", 1
        )
        goal_store.increment_rounds("goal-session")
        await stop(manager, turn=[_asked(), _said("Done.")], turn_id="t1")

    request = seen[0].event_data
    assert "The goal this turn is held to:" in request
    assert "Ship the parser fix" in request
    assert "Done when: its tests pass" in request


def _wrote_the_goal() -> list:
    """A turn's message pair for a call to `CreateGoal`."""
    return [
        ModelResponse(
            parts=[
                ToolCallPart(
                    tool_name="CreateGoal", args={"objective": "x"}, tool_call_id="g1"
                )
            ]
        ),
        ModelRequest(
            parts=[
                ToolReturnPart(
                    tool_name="CreateGoal", content="Goal set", tool_call_id="g1"
                )
            ]
        ),
    ]


@pytest.mark.asyncio
async def test_a_continuation_of_the_same_turn_is_held_each_round(
    gate, stop, blocked, goal_store
):
    """The budget is spent on the turn it belongs to, one round at a time."""
    with gate(report="done"):
        manager = HookManager(search_dirs=[])
        goal_store.create_goal("goal-session", "Ship the parser fix", "its tests pass")
        first = await stop(manager, turn=[_asked(), _said("Done.")], turn_id="t1")
        second = await stop(
            manager, turn=[_asked(), _said("Done again.")], turn_id="t1"
        )

    assert len(blocked(first)) == 1
    assert len(blocked(second)) == 1
    assert goal_store.get_goal("goal-session")["rounds_used"] == 2


@pytest.mark.asyncio
async def test_a_goal_from_another_turn_does_not_hold_this_one(
    gate, stop, blocked, goal_store
):
    """An abandoned contract cannot take a turn that starts on something else."""
    with gate(report="done") as (seen, _):
        manager = HookManager(search_dirs=[])
        goal_store.create_goal("goal-session", "Ship the parser fix", "its tests pass")
        await stop(manager, turn=[_asked(), _said("Done.")], turn_id="t1")
        results = await stop(
            manager,
            turn=[_asked("What is the weather in Jakarta?"), _said("Sunny.")],
            turn_id="t2",
        )

    assert blocked(results) == []
    assert "Ship the parser fix" not in seen[-1].event_data
    assert goal_store.get_goal("goal-session")["rounds_used"] == 1


@pytest.mark.asyncio
async def test_the_turn_that_only_wrote_the_goal_is_not_held(
    gate, stop, blocked, goal_store
):
    """Writing the contract is not starting the work, so there is nothing to continue."""
    with gate(report="done") as (seen, _):
        manager = HookManager(search_dirs=[])
        goal_store.create_goal("goal-session", "Ship the parser fix", "its tests pass")
        turn = [
            _asked("Write down a goal for tomorrow. Do not start yet."),
            *_wrote_the_goal(),
            _said("Goal set for tomorrow."),
        ]
        results = await stop(manager, turn=turn, turn_id="t1")

    assert blocked(results) == []
    assert goal_store.get_goal("goal-session")["rounds_used"] == 0
    assert "The goal this turn is held to" not in seen[0].event_data


@pytest.mark.asyncio
async def test_a_labelled_verdict_still_blocks_the_turn(gate, stop, blocked):
    """`Verdict: unfinished` is the answer the prompt asked for, with a label on
    it. Reading it as unreadable is a pass the judge never decided."""
    with gate(report="Verdict: unfinished — the parser tests were never run."):
        manager = HookManager(search_dirs=[])
        results = await stop(manager, turn=[_asked(), _said("Done.")], turn_id="t1")

    reasons = [result.reason for result in blocked(results)]
    assert len(reasons) == 1
    assert "the parser tests were never run" in reasons[0]


# The gate path above proves the reading end to end. These pin the shapes a live
# judge was measured to send: one line, sometimes labelled, sometimes emphasised,
# and the label must never turn prose into a verdict.
@pytest.mark.parametrize(
    "report, expected",
    [
        ("done", ("done", "")),
        (
            "unfinished — the parser tests were never run.",
            ("unfinished", "the parser tests were never run."),
        ),
        ("Verdict: unfinished — run the suite.", ("unfinished", "run the suite.")),
        ("**Verdict:** not-mine", ("not-mine", "")),
        ("Answer: done", ("done", "")),
        (
            "Final verdict — unfinished: the diff was never read",
            ("unfinished", "the diff was never read"),
        ),
        ("It looks broadly fine to me.", ("", "")),
        ("Verdict: it looks broadly fine", ("", "")),
    ],
)
def test_the_verdict_line_is_read_through_its_label(report, expected):
    assert _verdict(report) == expected


@pytest.mark.asyncio
async def test_the_judge_is_asked_for_a_shaped_verdict(gate, stop, blocked):
    """The gate asks through a schema, so a reply that does not fit it is a
    failed call the gate can see — not prose it has to guess at."""
    configs: list = []
    with gate(report="done", configs=configs) as (seen, _):
        manager = HookManager(search_dirs=[])
        await stop(manager, turn=[_asked(), _said("All green.")], turn_id="t1")

    assert configs[0].output_type is FinishVerdict


@pytest.mark.parametrize(
    "modifications, output, expected",
    [
        (
            {"verdict": "unfinished", "detail": "the suite was never run"},
            "",
            "unfinished — the suite was never run",
        ),
        ({"verdict": "done"}, '{"verdict": "done"}', "done"),
        # No shape at all — a judge that answered in prose is read as before.
        ({}, "unfinished — never read the diff", "unfinished — never read the diff"),
        ({"verdict": ""}, "it looks broadly fine", "it looks broadly fine"),
    ],
)
def test_a_shaped_answer_is_written_back_as_the_line_the_gate_reads(
    modifications, output, expected
):
    result = HookResult(success=True, output=output, modifications=modifications)
    assert _shaped_report(result) == expected


@pytest.mark.parametrize(
    "written, expected",
    [
        ("done", "done"),
        ("Unfinished.", "unfinished"),
        (" not-mine ", "not-mine"),
        ("**done**", "done"),
    ],
)
def test_the_shape_accepts_the_word_written_loosely(written, expected):
    """A model that answers in shape should not fail where prose passes."""
    assert FinishVerdict(verdict=written).verdict == expected
