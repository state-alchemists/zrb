"""The goal's part in the finish-nudge gate: holding a turn to an open goal, and
showing the judge the contract the turn answered."""

from typing import TYPE_CHECKING

from zrb.llm.capabilities.hook.contracts.interface import HookResult
from zrb.llm.contracts.shared.ambient_state import get_current_tool_session
from zrb.llm.contracts.shared.goal_store import (GOAL_TOOL_NAMES, Goal,
                                                 goal_manager, goal_text_line)

if TYPE_CHECKING:
    from zrb.llm.contracts.types import ToolCallPart

# The two statuses that take a goal out of the hands of the round loop. `resume`
# is deliberately absent: it reopens a contract rather than closing one.
_CLOSING_STATUSES = ("complete", "blocked")


def block_for_open_goal(payload: dict[str, object]) -> HookResult | None:
    """Hold the turn to this session's open goal, or None to let the judge decide.

    An open goal inside its round budget is a completion contract a program can
    read: the turn continues without a fresh-context model call. Once the goal
    is complete, blocked, or out of rounds, the judge is the only reader left,
    so the gate falls through to it unchanged.

    A goal holds one turn and its continuations, not the session. The payload's
    `turn_id` is the runner's own cursor for the turn, so a hook's block keeps
    it and the user's next message gets a new one — which is what keeps a goal
    abandoned at round one of three from taking a turn that starts on something
    else an hour later. The first Stop after the goal was written stamps it with
    its own turn; an ownerless goal is otherwise indistinguishable from one this
    turn wrote.

    A turn whose whole work was writing or reading the contract is let through
    too: there is nothing yet to continue, and holding it would ask the model to
    carry on with a job it was only asked to write down.
    """
    # The key the goal tools and the live-context line use, not the payload's
    # `run_scope`: that names the conversation, which a one-shot task leaves as
    # a fresh random value while the tool session stays the context's session.
    session_name = get_current_tool_session()
    goal = goal_manager.get_open_goal(session_name)
    if goal is None or goal["rounds_used"] >= goal["max_rounds"]:
        return None
    turn_id = _read_turn_id(payload)
    if goal["turn_id"] and turn_id and goal["turn_id"] != turn_id:
        return None
    if not goal["turn_id"] and turn_id:
        goal_manager.set_turn(session_name, turn_id)
    if _is_goal_only_turn(payload):
        return None
    charged = goal_manager.increment_rounds(session_name, turn_id)
    if charged is None:
        return None
    # The badge is not redrawn here: this hook runs in a pool thread whose context
    # carries no UI on purpose (`_copy_context_for_hook`). The turn reads the
    # store back into the badge when it settles.
    return HookResult.block(_create_goal_block_reason(charged))


def describe_goal_for_judge(payload: dict[str, object]) -> str:
    """The goal the verdict compares against, or "" when it is not this turn's.

    A goal from another turn is a contract the user has moved past, and showing
    it here is how a stale objective turns an unrelated answer into "unfinished".
    The same rule as the gate above, for the same reason.

    The turn that closes its goal is judged too, against the contract it closed:
    once the goal is complete the store no longer calls it open, and a verdict
    asked without it can only take the answer's word for what was promised.
    """
    goal = goal_manager.get_open_goal(get_current_tool_session())
    if goal is None:
        goal = _get_goal_closed_this_turn(payload)
    if goal is None:
        return ""
    turn_id = _read_turn_id(payload)
    if goal["turn_id"] and turn_id and goal["turn_id"] != turn_id:
        return ""
    if _is_goal_only_turn(payload):
        return ""
    return (
        f"- Objective: {goal_text_line(goal['objective'])}\n"
        f"- Done when: {goal_text_line(goal['done_when'])}"
    )


def _read_turn_id(payload: dict[str, object]) -> str:
    """The payload's turn id, or "" when it carries none.

    The payload is not trusted: a missing or non-string id leaves the goal's
    ownership alone rather than binding it to whatever sat in the slot.
    """
    value = payload.get("turn_id")
    return value if isinstance(value, str) else ""


def _is_goal_only_turn(payload: dict[str, object]) -> bool:
    """Whether the turn's whole work was the contract itself.

    `CreateGoal` alone is a turn that answered "what will you do", not one that
    started doing it. A turn that both wrote the goal and called anything else
    is work in progress and is held as before.
    """
    names = _read_turn_tool_names(payload.get("turn"))
    return bool(names) and names <= GOAL_TOOL_NAMES


def _read_turn_tool_names(turn: object) -> set[str]:
    """The names of the tools the turn called."""
    # lazy: zrb internal (heavy via transitive)
    from zrb.llm.contracts.types import ModelResponse, ToolCallPart

    if not isinstance(turn, (list, tuple)):
        return set()
    names: set[str] = set()
    for message in turn:
        if not isinstance(message, ModelResponse):
            continue
        for part in getattr(message, "parts", []):
            if isinstance(part, ToolCallPart):
                name = getattr(part, "tool_name", "")
                if isinstance(name, str) and name:
                    names.add(name)
    return names


def _create_goal_block_reason(goal: Goal) -> str:
    """What the next round is told: the contract, the budget, and the way out.

    The contract's words are model-authored, so they are rendered as text: a
    line break or a delimiter in them must not become another instruction.
    """
    remaining = goal["max_rounds"] - goal["rounds_used"]
    return (
        "[SYSTEM GOAL] This turn is held to a goal that is still open: "
        f"{goal_text_line(goal['objective'])}\n"
        f"Done when: {goal_text_line(goal['done_when'])}\n"
        f"Continue the work; {remaining} of {goal['max_rounds']} rounds remain. "
        "Call UpdateGoal with status `complete` when done_when is met, or "
        "`blocked` with the reason it cannot be — do not answer as if the goal "
        "were finished while it is open."
    )


def _get_goal_closed_this_turn(payload: dict[str, object]) -> Goal | None:
    """The session's goal when this turn was the one that moved it.

    `UpdateGoal` is the only way a goal stops being open, but the call alone is
    not proof of it: a call is refused when the goal was already closed by
    another turn, when the store cannot be written, or when `blocked` arrives
    without a reason. The proof is the status the call asked for, a return that
    is that status's success line rather than a refusal, and a store that now
    holds it. A turn that never moved the goal gets nothing here, which is what
    keeps a contract someone else finished from judging this answer.
    """
    closed = _read_status_closed_this_turn(payload.get("turn"))
    if closed is None:
        return None
    goal = goal_manager.get_goal(get_current_tool_session())
    if goal is None or goal.get("status") != closed:
        return None
    return goal


def _read_status_closed_this_turn(turn: object) -> str | None:
    """The status a successful `UpdateGoal` call in this turn moved the goal to.

    Read structurally: the call's `status` argument, paired with the
    `ToolReturnPart` that answers it. A refused call answers with a sentence —
    it already was complete, it could not be written — and that sentence is the
    one thing separating "this turn closed the contract" from "this turn found
    it closed".
    """
    if not isinstance(turn, (list, tuple)):
        return None
    for call_id, status in _read_update_goal_statuses(turn).items():
        answer = _find_answer_to(turn, call_id)
        if answer is not None and _is_goal_close_accepted(answer, status):
            return status
    return None


def _read_update_goal_statuses(turn: list | tuple) -> dict[str, str]:
    """Call id to the closing status an `UpdateGoal` call in the turn asked for.

    `resume` is not collected: it reopens a contract rather than closing one.
    """
    # lazy: zrb internal (heavy via transitive)
    from zrb.llm.contracts.types import ModelResponse, ToolCallPart

    asked: dict[str, str] = {}
    for message in turn:
        if not isinstance(message, ModelResponse):
            continue
        for part in getattr(message, "parts", []):
            if not isinstance(part, ToolCallPart):
                continue
            if getattr(part, "tool_name", "") != "UpdateGoal":
                continue
            status = _read_call_status(part)
            if status in _CLOSING_STATUSES:
                asked[part.tool_call_id or ""] = status
    return asked


def _find_answer_to(turn: list | tuple, call_id: str) -> object | None:
    """The `ToolReturnPart` answering ``call_id``, or ``None``."""
    # lazy: zrb internal (heavy via transitive)
    from zrb.llm.contracts.types import ModelRequest, ToolReturnPart

    for message in turn:
        if not isinstance(message, ModelRequest):
            continue
        for part in getattr(message, "parts", []):
            if not isinstance(part, ToolReturnPart):
                continue
            if (part.tool_call_id or "") == call_id:
                return part
    return None


def _read_call_status(part: "ToolCallPart") -> str:
    """The `status` argument of an `UpdateGoal` call, or "" when unreadable."""
    try:
        args = part.args_as_dict()
    except (ValueError, AttributeError):
        return ""
    status = args.get("status")
    return status if isinstance(status, str) else ""


def _is_goal_close_accepted(part: object, status: str) -> bool:
    """Whether an `UpdateGoal` return is the success line for ``status``.

    `update_goal` writes `[<session>] Goal complete: …` and `Goal blocked: …` on
    success, and a sentence on every refusal, so the line the store wrote is the
    evidence that the store took the status — not the status the call asked for.
    """
    if str(getattr(part, "outcome", "")).lower() in ("failed", "failure"):
        return False
    expected = "Goal blocked: " if status == "blocked" else "Goal complete: "
    return expected in str(getattr(part, "content", ""))
