"""Tools for the session goal: write the completion contract down once.

The record and the store shared with `hook/` live in
``contracts/shared/goal_store.py``; this module is the model-facing surface. A
goal is the criterion a turn is measured against, so the three tools are
visible, not deferred: a contract the model cannot see is one it never writes.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import Field

from zrb.llm.capabilities.permission import Capability, tag
from zrb.llm.capabilities.tool.purpose import Purpose, requires_purpose
from zrb.llm.contracts.shared.ambient_state import get_current_tool_session
from zrb.llm.contracts.shared.goal_badge import refresh_goal_badge
from zrb.llm.contracts.shared.goal_store import (
    DEFAULT_GOAL_ROUNDS,
    Goal,
    GoalManager,
    GoalUpdate,
    goal_manager,
    goal_round_number,
    goal_text_line,
    normalize_goal_session,
)

# The factories take an injected `goal_manager`; the alias is what they fall back
# to, since their own parameter shadows the store's name.
default_goal_manager = goal_manager


def goal_line(session: str = "") -> str:
    """One live-context line for the session's open goal, or ``""``.

    Rendered every turn the goal is open, beside the todo block: the criterion
    is the standing fact an answer is measured against, and a session that only
    saw it in the turn it was written is a session that forgot it.
    """
    session_name = normalize_goal_session(session or get_current_tool_session())
    goal = goal_manager.get_open_goal(session_name)
    if goal is None:
        return ""
    return (
        f"- Goal (round {goal_round_number(goal)}/{goal['max_rounds']}): "
        f"{goal_text_line(goal['objective'])} — "
        f"done when: {goal_text_line(goal['done_when'])}"
    )


def create_create_goal_tool(goal_manager: GoalManager | None = None):
    """Build `CreateGoal`: write the completion contract down once."""
    manager = goal_manager if goal_manager is not None else default_goal_manager

    @requires_purpose
    async def create_goal(
        objective: Annotated[
            str,
            Field(
                description="What the job must accomplish, in one sentence.",
                min_length=1,
            ),
        ],
        done_when: Annotated[
            str,
            Field(
                description=(
                    "The observable condition that says it is done — a test that "
                    "passes, a file that exists, a command that exits 0. Not "
                    "'the work is done'."
                ),
                min_length=1,
            ),
        ],
        max_rounds: Annotated[
            int,
            Field(
                description=(
                    "How many times the finish gate may continue the turn before "
                    "it hands the decision to the judge (1-8, default 3)."
                )
            ),
        ] = DEFAULT_GOAL_ROUNDS,
        purpose: Purpose = "",
    ) -> str:
        """
        Declares the completion contract for this session: what the job must
        accomplish, and the observable condition that says it is done.

        Use it at the start of a job that will take more than one step, before
        the first change — and reach for it whenever the job can be stated as a
        condition, not only when the work looks large: a sweep of several fixes,
        a release, an audit the user will come back to. A session without a goal
        is judged turn by turn, so a job that needs more than one turn to finish
        has nothing holding it open. While the goal is open and inside its round
        budget, the finish gate continues the turn against `done_when` instead of
        judging it. One goal per session: finish or block the open one with
        `UpdateGoal` before creating another.
        """
        session_name = normalize_goal_session(get_current_tool_session())
        objective = objective.strip()
        done_when = done_when.strip()
        refusal = _find_create_refusal(manager, session_name, objective, done_when)
        if refusal is not None:
            return refusal
        try:
            goal = manager.create_goal(session_name, objective, done_when, max_rounds)
        except OSError as e:
            return _unwritable(e)
        refresh_goal_badge(session_name, manager=manager)
        return (
            f"[{session_name}] Goal set: {goal['objective']}\n"
            f"Done when: {goal['done_when']}\n"
            f"Rounds: 0/{goal['max_rounds']} used\n"
            "It stays open until UpdateGoal marks it `complete`, or `blocked` "
            "with a reason. While it is open, the turn is held to this "
            "condition."
        )

    create_goal.__name__ = "CreateGoal"
    return tag(create_goal, Capability.META)


def create_update_goal_tool(goal_manager: GoalManager | None = None):
    """Build `UpdateGoal`: close, block, or reopen the session's goal."""
    manager = goal_manager if goal_manager is not None else default_goal_manager

    @requires_purpose
    async def update_goal(
        status: Annotated[
            GoalUpdate,
            Field(
                description=(
                    "`complete` when done_when is met and verified, `blocked` "
                    "when the goal cannot be finished, `resume` to reopen a "
                    "closed goal with a fresh round budget."
                )
            ),
        ],
        reason: Annotated[
            str,
            Field(
                description=(
                    "Required for `blocked`: what stopped the work, so the user "
                    "and the next turn know what to unblock."
                )
            ),
        ] = "",
        purpose: Purpose = "",
    ) -> str:
        """
        Moves this session's goal to `complete`, `blocked`, or back to `open`
        with `resume`.

        Call it with `complete` only when `done_when` is met and verified — the
        test run, the read-back — and with `blocked` plus a reason when the goal
        cannot be finished. `resume` reopens a completed or blocked goal.
        """
        session_name = normalize_goal_session(get_current_tool_session())
        goal = manager.get_goal(session_name)
        if goal is None:
            return _no_goal_message(session_name)
        refusal = _find_update_refusal(goal, session_name, status, reason)
        if refusal is not None:
            return refusal
        try:
            updated = manager.update_goal(session_name, status, reason)
        except OSError as e:
            return _unwritable(e)
        if updated is None:
            return (
                f"The goal for session '{session_name}' could not be moved to "
                f"`{status}`. [SYSTEM SUGGESTION]: call ReadGoal to see its "
                "current state."
            )
        refresh_goal_badge(session_name, manager=manager)
        return _format_updated_goal(session_name, updated)

    update_goal.__name__ = "UpdateGoal"
    return tag(update_goal, Capability.META)


def create_read_goal_tool(goal_manager: GoalManager | None = None):
    """Build `ReadGoal`: what this session is trying to finish, and how far it is."""
    manager = goal_manager if goal_manager is not None else default_goal_manager

    @requires_purpose
    async def read_goal(
        purpose: Purpose = "",
    ) -> str:
        """
        Returns the session's open goal, its done-when, and the rounds used and
        remaining.

        Re-read it before reporting progress: the goal is the completion
        contract, not the conversation's memory of it.
        """
        session_name = normalize_goal_session(get_current_tool_session())
        goal = manager.get_goal(session_name)
        if goal is None:
            return _no_goal_message(session_name)
        if goal["status"] != "open":
            reason = (
                f"\nBlocked reason: {goal['blocked_reason']}"
                if goal["status"] == "blocked" and goal["blocked_reason"]
                else ""
            )
            return (
                f"No open goal for session '{session_name}'; the last one is "
                f"{goal['status']}.\n"
                f"Objective: {goal['objective']}{reason}\n"
                "[SYSTEM SUGGESTION]: call UpdateGoal with `resume` to reopen "
                "it, or CreateGoal to state a new one."
            )
        remaining = goal["max_rounds"] - goal["rounds_used"]
        return (
            f"[{session_name}] Goal (round {goal_round_number(goal)}/"
            f"{goal['max_rounds']}): {goal['objective']}\n"
            f"Done when: {goal['done_when']}\n"
            f"Rounds: {goal['rounds_used']}/{goal['max_rounds']} used, "
            f"{remaining} remaining\n"
            f"Created: {goal['created_at']}\n"
            f"Updated: {goal['updated_at']}"
        )

    read_goal.__name__ = "ReadGoal"
    return tag(read_goal, Capability.META)


def create_goal_tools(goal_manager: GoalManager | None = None) -> list:
    """Return the three goal tools, all visible: a contract nobody sees is unused."""
    return [
        create_create_goal_tool(goal_manager),
        create_update_goal_tool(goal_manager),
        create_read_goal_tool(goal_manager),
    ]


def _no_goal_message(session_name: str) -> str:
    return (
        f"No goal for session '{session_name}'. "
        "[SYSTEM SUGGESTION]: call CreateGoal to write down what this "
        "job must achieve and how you will know it is done."
    )


def _find_create_refusal(
    manager: GoalManager, session_name: str, objective: str, done_when: str
) -> str | None:
    if not objective or not done_when:
        return (
            "Error: CreateGoal needs a non-empty objective and done_when. "
            "[SYSTEM SUGGESTION]: say what the job must accomplish, and the "
            "observable condition that says it is done — a test that "
            "passes, a file that exists, a command that exits 0. Nothing "
            "was written."
        )
    open_goal = manager.get_open_goal(session_name)
    if open_goal is not None:
        return (
            f"Error: session '{session_name}' already has an open goal: "
            f"{open_goal['objective']}\n"
            "[SYSTEM SUGGESTION]: call UpdateGoal first — status `complete` "
            "when `done_when` is met, or `blocked` with the reason — then "
            "create the new goal."
        )
    return None


def _find_update_refusal(
    goal: Goal, session_name: str, status: GoalUpdate, reason: str
) -> str | None:
    if status == "resume":
        if goal["status"] == "open":
            return (
                f"The goal for session '{session_name}' is already open. "
                "[SYSTEM SUGGESTION]: continue the work, then call "
                "UpdateGoal with `complete` when done_when is met."
            )
    elif goal["status"] != "open":
        return (
            f"The goal for session '{session_name}' is already "
            f"{goal['status']}. [SYSTEM SUGGESTION]: call CreateGoal to "
            "state a new one, or UpdateGoal with `resume` to reopen it."
        )
    elif status == "blocked" and not reason.strip():
        return (
            "Error: UpdateGoal(status='blocked') needs a reason. "
            "[SYSTEM SUGGESTION]: name what stopped the work, e.g. "
            "reason='the upstream API returns 403, and the key is missing'."
        )
    return None


def _format_updated_goal(session_name: str, updated: Goal) -> str:
    if updated["status"] == "open":
        return (
            f"[{session_name}] Goal open again: {updated['objective']}\n"
            f"Done when: {updated['done_when']}\n"
            f"Rounds: 0/{updated['max_rounds']} used"
        )
    if updated["status"] == "blocked":
        return (
            f"[{session_name}] Goal blocked: {updated['objective']}\n"
            f"Reason: {updated['blocked_reason']}"
        )
    return (
        f"[{session_name}] Goal complete: {updated['objective']}\n"
        "Call CreateGoal if the job has another criterion to meet."
    )


def _unwritable(error: OSError) -> str:
    """The store could not be written: say so, and carry on without a goal.

    A tool that raises takes the turn with it, and a goal that could not be
    persisted is not a reason to lose an answer that was already composed. The
    model must not believe the contract is in force when it is not.
    """
    return (
        f"[SYSTEM SUGGESTION]: the goal store could not be written ({error}). "
        "Nothing was written. Do not retry: report it to the user and carry on "
        "without a goal."
    )
