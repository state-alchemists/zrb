"""`/goal`: the session's completion contract as the store holds it.

`CreateGoal` writes the goal down and the live-context line shows it to the
model every turn; a person who wants to read it has had to ask the model to
repeat itself. This command reads the store the finish gate reads, so the answer
cannot drift from the contract the turn is actually held to.

Like `/usage`, the reply is drawn in the panel above the input where the UI has
one: an objective and a done-when are read while the conversation keeps
scrolling, and a contract read once and lost to scrollback is a contract nobody
refers to.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from zrb.config.config import CFG
from zrb.llm.contracts.shared.goal_store import (
    Goal,
    goal_manager,
    goal_round_number,
    normalize_goal_session,
)
from zrb.llm.orchestration.custom_command.action_command import ActionCommand
from zrb.llm.orchestration.custom_command.any_custom_command import AnyCustomCommand
from zrb.llm.orchestration.custom_command.session_state import (
    format_stamp,
    get_ui_session_name,
)

if TYPE_CHECKING:
    from zrb.llm.presentation.ui.any_ui import AnyUI

# Four spaces for a section body under a two-space heading, as `/usage` lays out.
_BODY_INDENT = "    "


def create_goal_commands() -> list[AnyCustomCommand]:
    """One command per configured alias.

    No fallback alias: `CFG.LLM_UI_COMMAND_GOAL` already carries `/goal`, and an
    empty list means "off" the way it does for every other UI command.
    """
    return [
        ActionCommand(
            alias,
            _handle_goal,
            description=(
                "/goal — the contract this session is held to: objective, "
                "done-when, and the rounds it has used"
            ),
            can_run_while_thinking=True,
            panel_title="Goal",
        )
        for alias in CFG.LLM_UI_COMMAND_GOAL
    ]


def _handle_goal(kwargs: dict[str, str], ui: "AnyUI | None") -> str:
    session = normalize_goal_session(get_ui_session_name(ui))
    goal = goal_manager.get_goal(session)
    if goal is None:
        return (
            f"  No goal for session '{session}'.\n\n"
            "  A goal is the contract a turn is held to: the model writes one "
            "with\n  CreateGoal when a job needs an observable stopping point."
        )
    return render_goal(goal, session)


def render_goal(goal: Goal, session: str) -> str:
    """The contract as a person reads it: state first, then the words.

    The panel draws the title, so the body does not say "goal" again — it opens
    with the session it belongs to, since the store is per session and a reader
    looking at two terminals needs to know which one this is.
    """
    lines = [
        f"  session   {session}",
        f"  status    {_format_status(goal)}",
        f"  updated   {format_stamp(goal['updated_at'])}",
    ]
    if goal["blocked_reason"]:
        lines.append(f"  blocked   {_collapse_whitespace(goal['blocked_reason'])}")
    lines.extend(
        [
            "",
            "  objective",
            f"{_BODY_INDENT}{_collapse_whitespace(goal['objective'])}",
            "",
            "  done when",
            f"{_BODY_INDENT}{_collapse_whitespace(goal['done_when'])}",
        ]
    )
    return "\n".join(lines)


def _format_status(goal: Goal) -> str:
    """`open · round 2 of 3`, `complete`, or `blocked`.

    The round reads the same way the live-context line reads it — the turn in
    play, not the rounds spent — so the panel and the prompt never disagree.
    """
    if goal["status"] != "open":
        return goal["status"]
    return f"open · round {goal_round_number(goal)} of {goal['max_rounds']}"


def _collapse_whitespace(text: str) -> str:
    """*text* on one line: an objective is model-authored and may carry breaks.

    Plain text for a terminal and for the web page's `textContent`, so nothing
    is escaped: what a person wrote is what a person reads.
    """
    return " ".join(text.split())
