"""The goal, as a status badge: the one line a session shows while it is open.

The badge has four callers in three layers — the two goal tools, the finish gate,
the start of a turn, and `/load` — so it lives here, below all of them, rather
than in any one of their packages: a helper in `capabilities.tool` is imported by
`capabilities.hook`, and a helper in `presentation` is imported by neither.

It sits beside the store it reads for the same reason `goal_text_line` does:
the store already owns the two ways a goal is written down for another reader,
one for the prompt and one for a person.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from zrb.llm.contracts.shared.agent_state import get_current_ui
from zrb.llm.contracts.shared.ambient_state import get_current_tool_session
from zrb.llm.contracts.shared.goal_store import (
    Goal,
    GoalManager,
    goal_manager,
    goal_round_number,
    normalize_goal_session,
)

if TYPE_CHECKING:
    from zrb.llm.presentation.ui.any_ui import AnyUI

# The status-badge key the goal owns; `set_status_badge(key, None)` clears it.
GOAL_BADGE_KEY = "goal"

_BLOCKED = "blocked"


def refresh_goal_badge(
    session: str = "",
    ui: "AnyUI | None" = None,
    manager: GoalManager | None = None,
) -> None:
    """Mirror the session's goal in its status badge, or clear the badge.

    Called wherever a goal changes, so the badge reads the store instead of
    keeping a copy of it that can fall behind. A UI with no status bar ignores
    this (`AnyUIDisplay`'s default is a no-op), which is why every caller can
    call it unconditionally.
    """
    target = ui if ui is not None else get_current_ui()
    if target is None:
        return
    store = manager if manager is not None else goal_manager
    session_name = _session_name(session)
    target.display.set_status_badge(
        GOAL_BADGE_KEY, goal_badge_text(store.get_goal(session_name))
    )


def _session_name(session: "str | None") -> str:
    """The session to read, tolerating a UI that cannot name itself.

    A `MultiUI` fanned over partial children reports a stand-in where a name
    should be, and a UI built without one reports ``None``. Either falls back to
    the ambient session — the same default an unnamed tool call already uses —
    so a badge refresh can never be the thing that breaks a turn.
    """
    if isinstance(session, str) and session.strip():
        return normalize_goal_session(session)
    return normalize_goal_session(get_current_tool_session())


def goal_badge_text(goal: "Goal | None") -> str | None:
    """The badge: the round in play, `blocked`, or nothing when there is no goal.

    A finished goal clears the badge rather than announcing itself: the badge is
    the state a session is *in*, and a contract that was met is no longer one.
    """
    if goal is None or goal["status"] == "complete":
        return None
    if goal["status"] == _BLOCKED:
        return "🎯 blocked"
    return f"🎯 {goal_round_number(goal)}/{goal['max_rounds']}"
