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


def _closed_the_goal() -> list:
    """A turn's message pair for a call to `UpdateGoal`."""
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
                    tool_name="UpdateGoal", content="Goal complete", tool_call_id="g1"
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
        goal_store.update_goal("goal-session", "complete")
        await stop(
            manager,
            turn=[_asked(), *_ran_the_tests(), *_closed_the_goal(), _said("Done.")],
            turn_id="t1",
        )

    request = seen[0].event_data
    assert "Ship the parser fix" in request
    assert "Done when: its tests pass" in request
