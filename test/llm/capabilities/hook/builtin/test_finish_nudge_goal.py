"""What the judge is told about a goal the turn closed.

A completed goal stops holding the turn, so the judge runs — and it has to run
against the contract the answer claims to meet, not the answer's account of it.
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


def _ran_the_tests() -> list:
    """A turn's message pair for a call to `Shell`."""
    return [
        ModelResponse(
            parts=[
                ToolCallPart(
                    tool_name="Shell", args={"command": "pytest"}, tool_call_id="s1"
                )
            ]
        ),
        ModelRequest(
            parts=[
                ToolReturnPart(
                    tool_name="Shell", content="12 passed", tool_call_id="s1"
                )
            ]
        ),
    ]


def _closed_the_goal(status: str = "complete") -> list:
    """A turn's message pair for a call to `UpdateGoal` the store accepted."""
    line = (
        "Goal blocked: Fix the parser"
        if status == "blocked"
        else ("Goal complete: Fix the parser")
    )
    return [
        ModelResponse(
            parts=[
                ToolCallPart(
                    tool_name="UpdateGoal",
                    args={"status": status},
                    tool_call_id="g1",
                )
            ]
        ),
        ModelRequest(
            parts=[
                ToolReturnPart(
                    tool_name="UpdateGoal",
                    content=f"[goal-session] {line}",
                    tool_call_id="g1",
                )
            ]
        ),
    ]


def _was_refused_the_goal() -> list:
    """The same call, answered by the store with the refusal it writes."""
    return [
        ModelResponse(
            parts=[
                ToolCallPart(
                    tool_name="UpdateGoal",
                    args={"status": "complete"},
                    tool_call_id="g1",
                )
            ]
        ),
        ModelRequest(
            parts=[
                ToolReturnPart(
                    tool_name="UpdateGoal",
                    content=(
                        "The goal for session 'goal-session' is already complete. "
                        "[SYSTEM SUGGESTION]: call CreateGoal to state a new one."
                    ),
                    tool_call_id="g1",
                )
            ]
        ),
    ]


@pytest.mark.asyncio
async def test_the_judge_reads_the_goal_the_turn_completed(
    gate, stop, blocked, goal_store
):
    """A closed contract is still the one the answer claims to meet."""
    with gate(report="done") as (seen, _):
        manager = HookManager(search_dirs=[])
        goal_store.create_goal("goal-session", "Ship the parser fix", "its tests pass")
        closed_this_turn = _closed_the_goal()
        goal_store.update_goal("goal-session", "complete")
        await stop(
            manager,
            turn=[_asked(), *_ran_the_tests(), *closed_this_turn, _said("Done.")],
            turn_id="t1",
        )

    request = seen[0].event_data
    assert "Ship the parser fix" in request
    assert "Done when: its tests pass" in request


@pytest.mark.asyncio
async def test_a_refused_update_does_not_lend_its_contract_to_the_judge(
    gate, stop, blocked, goal_store
):
    """The goal was closed before this turn; the call found it closed.

    The call is in the transcript, so a gate that trusts its presence would
    judge this answer against someone else's contract.
    """
    with gate(report="done") as (seen, _):
        manager = HookManager(search_dirs=[])
        goal_store.create_goal("goal-session", "Someone else's contract", "elsewhere")
        goal_store.update_goal("goal-session", "complete")
        await stop(
            manager,
            turn=[_asked(), *_was_refused_the_goal(), _said("Done.")],
            turn_id="t1",
        )

    assert "Someone else's contract" not in seen[0].event_data


@pytest.mark.asyncio
async def test_a_failed_update_does_not_lend_its_contract_to_the_judge(
    gate, stop, blocked, goal_store
):
    """The store rejected the write, so nothing was closed by this turn."""
    with gate(report="done") as (seen, _):
        manager = HookManager(search_dirs=[])
        goal_store.create_goal("goal-session", "Someone else's contract", "elsewhere")
        closed = _closed_the_goal()
        closed[1].parts[0].outcome = "failed"
        goal_store.update_goal("goal-session", "complete")
        await stop(manager, turn=[_asked(), *closed, _said("Done.")], turn_id="t1")

    assert "Someone else's contract" not in seen[0].event_data
