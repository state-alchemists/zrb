"""Single sub-agent task execution, lifecycle hooks, and live-session wiring."""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING, cast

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
    from zrb.llm.orchestration.subagent.any_live_sub_agent_session import (
        AnyLiveSubAgentSession,
    )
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
    envelope = _format_envelope(deliverable, non_goals, task, additional_context)
    run = _TaskRun(
        agent_name=agent_name,
        agent_id=uuid.uuid4().hex[:8],
        activity_session_id=get_session_ownership_key(get_current_tool_session()),
        sub_agent_manager=sub_agent_manager,
        ui=ui,
        yolo=yolo,
        task_label=deliverable or task,
    )
    try:
        return await _execute_run(run, envelope, flush_ui)
    except asyncio.CancelledError:
        if run.session is not None and run.session.consume_cancelled_flag():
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
        await _release_run(run)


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


@dataclass
class _TaskRun:
    """One delegated run: its identity, and what it must release however it ends."""

    agent_name: str
    agent_id: str
    activity_session_id: str
    sub_agent_manager: SubAgentManagerAPI
    ui: AnyUI
    yolo: bool | None
    task_label: str
    session: AnyLiveSubAgentSession | None = None
    tracks_activity: bool = False
    started: bool = False


async def _execute_run(run: _TaskRun, envelope: str, flush_ui: bool) -> AgentTaskResult:
    sub_agent = run.sub_agent_manager.create_agent(run.agent_name, yolo=run.yolo)
    if not sub_agent:
        return AgentTaskResult(
            run.agent_name,
            None,
            agent_not_found_message(run.agent_name, run.sub_agent_manager),
        )
    _start_activity_tracking(run)
    run.session = _register_live_session(run)
    run.started = True
    await fire_subagent_hook(HookEvent.SUBAGENT_START, run.agent_name, run.agent_id)
    result, history = await run_subagent_turn(
        SubAgentTurn(
            agent=sub_agent,
            message=envelope,
            ui=run.ui,
            name=run.agent_name,
            # Own scope so read-before-overwrite tracking does not credit the
            # parent's reads; empty string mints a fresh unique scope.
            run_scope=run.session.run_scope if run.session is not None else "",
            limiter=get_run_llm_limiter(),
            yolo=run.yolo,
            # Delegated turns are never the user's own turn, so listeners
            # (speech, self-review, sandbox publishing) see `nested_run: true`.
            nested=True,
        )
    )
    final_result = _finalize_successful_run(run, flush_ui, history, result)
    transcript = None if final_result is None else str(final_result)
    return AgentTaskResult(run.agent_name, transcript, None)


async def _release_run(run: _TaskRun) -> None:
    _release_live_session_turn(run.session, run.agent_id)
    if run.tracks_activity:
        agent_activity_registry.finish(run.agent_id, session_id=run.activity_session_id)
    if run.started:
        await fire_subagent_hook(HookEvent.SUBAGENT_STOP, run.agent_name, run.agent_id)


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


def _start_activity_tracking(run: _TaskRun) -> None:
    """Register this run in the activity panel and label its output stream."""
    ui = run.ui
    if not isinstance(ui, HasActivityTracking):
        return
    ui.set_activity_id(run.agent_id)
    ordinal = agent_activity_registry.start(
        run.agent_id,
        run.agent_name,
        task=run.task_label,
        session_id=run.activity_session_id,
    )
    run.tracks_activity = True
    if not ui.label:
        ui.set_label(f"[{run.agent_name} #{ordinal}] ")


def _register_live_session(run: _TaskRun):
    """Register a `BufferedUI` run so a human can steer or cancel it while it works."""
    if not isinstance(run.ui, BufferedUI):
        return None
    session = get_live_session_registry().add_session(
        run.activity_session_id,
        run.agent_id,
        run.agent_name,
        run.sub_agent_manager,
        run.ui,
        yolo_override=run.yolo,
    )
    session.cancelled_by_human = False
    session.active_task = asyncio.current_task()
    start_titling(session, run.task_label)
    return session


def _finalize_successful_run(
    run: _TaskRun, flush_ui: bool, history: list[object], result: object
) -> object:
    """Close out a finished delegation and note where its transcript was saved."""
    if flush_ui:
        run.ui.display.flush_to_parent()
    get_live_session_registry().mark_turn_finished(
        run.activity_session_id, run.agent_id, history
    )
    session = run.session
    if session is not None:
        cast(BufferedUI, session.buffered_ui).append_to_output("<Done>")
    conversation_name = format_delegated_session_name(
        get_current_tool_session(), run.agent_name, run.agent_id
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
