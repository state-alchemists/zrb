"""Single sub-agent task execution, lifecycle hooks, and live-session wiring."""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING

from zrb.config.config import CFG
from zrb.llm.capabilities.hook.contracts.types import HookEvent
from zrb.llm.capabilities.hook.manager import get_run_hook_manager
from zrb.llm.capabilities.tool.delegate.history import persist_subagent_history
from zrb.llm.capabilities.tool.delegate.roster import agent_not_found_message
from zrb.llm.contracts.config.limiter import get_run_llm_limiter
from zrb.llm.contracts.shared.agent_activity import (
    HasActivityTracking,
    agent_activity_registry,
)
from zrb.llm.contracts.shared.ambient_state import (
    get_active_worktree,
    get_current_tool_session,
    get_session_ownership_key,
)
from zrb.llm.contracts.shared.delegation_api import (
    get_live_session_registry,
    start_titling,
)
from zrb.llm.contracts.shared.subagent_turn import SubAgentTurn, run_subagent_turn
from zrb.llm.contracts.util.subagent_session_naming import format_delegated_session_name
from zrb.llm.presentation.ui.buffered.ui import BufferedUI

if TYPE_CHECKING:
    from zrb.llm.contracts.shared.delegation_api import SubAgentManagerAPI
    from zrb.llm.presentation.ui.any_ui import AnyUI


@dataclass
class AgentTaskResult:
    """Result from running a single agent task."""

    agent_name: str
    result: str | None
    error: str | None

    @property
    def success(self) -> bool:
        return self.error is None or self.error == ""


async def run_agent_task(
    agent_name: str,
    deliverable: str,
    non_goals: list[str],
    task: str,
    additional_context: str,
    sub_agent_manager: SubAgentManagerAPI,
    ui: AnyUI,
    flush_ui: bool = False,
    yolo: bool | None = None,
) -> AgentTaskResult:
    """Run one sub-agent task. `yolo=None` inherits the parent's setting."""
    full_message = _format_envelope(deliverable, non_goals, task, additional_context)
    agent_id = uuid.uuid4().hex[:8]
    activity_session_id = get_session_ownership_key(get_current_tool_session())
    session = None
    tracks_activity = False
    started = False
    try:
        sub_agent = sub_agent_manager.create_agent(agent_name, yolo=yolo)
        if not sub_agent:
            return AgentTaskResult(
                agent_name,
                None,
                agent_not_found_message(agent_name, sub_agent_manager),
            )
        if isinstance(ui, HasActivityTracking):
            _start_activity_tracking(
                ui, agent_id, agent_name, deliverable or task, activity_session_id
            )
            tracks_activity = True
        session = _register_live_session(
            ui,
            activity_session_id,
            agent_id,
            agent_name,
            sub_agent_manager,
            yolo,
            deliverable or task,
        )
        started = True
        await fire_subagent_hook(HookEvent.SUBAGENT_START, agent_name, agent_id)
        result, history = await run_subagent_turn(
            SubAgentTurn(
                agent=sub_agent,
                message=full_message,
                ui=ui,
                name=agent_name,
                # Own scope so read-before-overwrite tracking does not credit the
                # parent's reads; empty string mints a fresh unique scope.
                run_scope=session.run_scope if session is not None else "",
                limiter=get_run_llm_limiter(),
                yolo=yolo,
                # Delegated turns are never the user's own turn, so listeners
                # (speech, self-review, sandbox publishing) see `nested_run: true`.
                nested=True,
            )
        )
        final_result = _finalize_successful_run(
            ui,
            session,
            flush_ui,
            activity_session_id,
            agent_id,
            agent_name,
            history,
            result,
        )
        return AgentTaskResult(agent_name, _format_transcript(final_result), None)
    except asyncio.CancelledError:
        if session is not None and session.consume_cancelled_flag():
            return AgentTaskResult(agent_name, None, "Cancelled by user")
        raise
    except RecursionError:
        return AgentTaskResult(
            agent_name,
            None,
            "Recursion depth exceeded. [SYSTEM SUGGESTION]: The sub-agent is looping — "
            "simplify the task or break it into smaller steps.",
        )
    except Exception as e:  # noqa: BLE001
        return AgentTaskResult(agent_name, None, str(e))
    finally:
        _release_live_session_turn(session, agent_id)
        if tracks_activity:
            agent_activity_registry.finish(agent_id, session_id=activity_session_id)
        if started:
            await fire_subagent_hook(HookEvent.SUBAGENT_STOP, agent_name, agent_id)


async def fire_subagent_hook(event: HookEvent, agent_name: str, agent_id: str) -> None:
    """Fire SubagentStart/Stop (observe-only) on the active hook manager. Never raises."""
    manager = get_run_hook_manager()
    try:
        await manager.execute_hooks(
            event,
            {"agent_type": agent_name, "agent_id": agent_id},
            agent_type=agent_name,
            agent_id=agent_id,
        )
    except asyncio.CancelledError:
        # Swallowed: Stop hooks fire from `finally`, where a stray cancel must
        # not override an already-settled result.
        CFG.LOGGER.debug(f"Delegation hook '{event}' cancelled")
    except Exception as e:
        CFG.LOGGER.debug(f"Delegation hook '{event}' failed: {e}")


def _format_envelope(
    deliverable: str,
    non_goals: list[str] | str,
    task: str,
    additional_context: str,
) -> str:
    """Assemble the scope-clamped envelope the sub-agent reads first."""
    if isinstance(non_goals, list) and non_goals:
        non_goals_block = "\n".join(f"  - {item}" for item in non_goals)
    elif isinstance(non_goals, str) and non_goals.strip():
        non_goals_block = f"  - {non_goals.strip()}"
    else:
        non_goals_block = "  - (none declared)"
    context_block = additional_context.strip() if additional_context else "(none)"
    active_wt = get_active_worktree()
    if active_wt:
        wt_line = f"Active worktree: {active_wt}"
        context_block = (
            f"{context_block}\n{wt_line}" if context_block != "(none)" else wt_line
        )
    return (
        f"DELIVERABLE: {deliverable}\n"
        f"NON-GOALS (do NOT do these, even if obviously related):\n"
        f"{non_goals_block}\n\n"
        f"TASK: {task}\n\n"
        f"CONTEXT:\n{context_block}\n\n"
        "BEFORE RETURNING: confirm the deliverable exists exactly as stated "
        "and no non-goal was violated. If the work expanded beyond the "
        "deliverable, stop and report what you skipped rather than including it."
    )


def _start_activity_tracking(
    ui: HasActivityTracking,
    agent_id: str,
    agent_name: str,
    task_label: str,
    activity_session_id: str,
) -> None:
    """Register this run in the activity panel and label its output stream."""
    ui.set_activity_id(agent_id)
    ordinal = agent_activity_registry.start(
        agent_id, agent_name, task=task_label, session_id=activity_session_id
    )
    if not ui.label:
        ui.set_label(f"[{agent_name} #{ordinal}] ")


def _register_live_session(
    ui: AnyUI,
    activity_session_id: str,
    agent_id: str,
    agent_name: str,
    sub_agent_manager: SubAgentManagerAPI,
    yolo: bool | None,
    task_text: str,
):
    """Register a `BufferedUI` run so a human can steer or cancel it while it works."""
    if not isinstance(ui, BufferedUI):
        return None
    session = get_live_session_registry().add_session(
        activity_session_id,
        agent_id,
        agent_name,
        sub_agent_manager,
        ui,
        yolo_override=yolo,
    )
    session.cancelled_by_human = False
    session.active_task = asyncio.current_task()
    start_titling(session, task_text)
    return session


def _finalize_successful_run(
    ui: AnyUI,
    session,
    flush_ui: bool,
    activity_session_id: str,
    agent_id: str,
    agent_name: str,
    history: list[object],
    result: object,
) -> object:
    """Close out a finished delegation and note where its transcript was saved."""
    if flush_ui:
        ui.display.flush_to_parent()
    get_live_session_registry().mark_turn_finished(
        activity_session_id, agent_id, history
    )
    if session is not None:
        session.buffered_ui.append_to_output("<Done>")
    conversation_name = format_delegated_session_name(
        get_current_tool_session(), agent_name, agent_id
    )
    persist_subagent_history(conversation_name, history)
    if session is not None:
        session.persist_history = partial(persist_subagent_history, conversation_name)
    if result:
        return f"{result}\n\n(Transcript saved as '{conversation_name}')"
    return result


def _release_live_session_turn(session, agent_id: str) -> None:
    """Release turn ownership on failure or cancellation without draining pending messages."""
    if session is not None and session.is_turn_owner():
        get_live_session_registry().mark_turn_finished(
            session.session_id,
            agent_id,
            session.history,
            drain_pending=False,
        )


def _format_transcript(result: object) -> str | None:
    """Render a finished delegation's output as text, or ``None`` when empty."""
    return None if result is None else str(result)
