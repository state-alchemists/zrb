"""Tools for entering and leaving read-only plan mode.

The mutable mode state is shared by pydantic-ai's per-tool task snapshots.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import Field

from zrb.llm.capabilities.permission import Capability, tag
from zrb.llm.capabilities.permission.state import AgentMode, set_current_agent_mode
from zrb.llm.capabilities.tool.purpose import Purpose, requires_purpose
from zrb.llm.capabilities.tool.wrapper import tool_safe_async


@tool_safe_async
@requires_purpose
async def enter_plan_mode(
    reason: Annotated[
        str, Field(description="Optionally records why you entered plan mode.")
    ] = "",
    purpose: Purpose = "",
) -> str:
    """
    Switch to read-only PLAN mode for safe discovery.

    Enter it when the user asks for a plan before changes, or when a multi-step
    change should be agreed before anything is edited. While in PLAN mode, file
    edits, shell commands, and delegation are blocked; reading, searching,
    analysis, and web research stay available.
    """
    set_current_agent_mode(AgentMode.PLAN)
    suffix = f" Reason: {reason}" if reason else ""
    return (
        "Entered PLAN mode (read-only): edits, shell, and delegation are "
        "blocked. Investigate, then call ExitPlanMode with your concrete plan "
        f"to resume normal execution.{suffix}"
    )


@tool_safe_async
@requires_purpose
async def exit_plan_mode(
    plan: Annotated[
        str,
        Field(
            description=(
                "The concrete, ordered change list (what changes land where "
                "and why), shown to the user for approval before any edits "
                "are made."
            )
        ),
    ],
    purpose: Purpose = "",
) -> str:
    """
    Leave PLAN mode and present the completed plan so execution can begin.
    """
    set_current_agent_mode(AgentMode.BUILD)
    return f"Exited PLAN mode; resuming BUILD mode. Proposed plan:\n\n{plan}"


enter_plan_mode.__name__ = "EnterPlanMode"
exit_plan_mode.__name__ = "ExitPlanMode"
tag(enter_plan_mode, Capability.META)
tag(exit_plan_mode, Capability.META)
