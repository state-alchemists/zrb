"""Delegating in this turn — one task or a fan-out — and joining what comes back.

`fan_out_child` runs one child of a batch inside the worktree it asked for,
`fan_out_isolation` gives it that worktree and settles it afterwards,
`fan_out_report` is the text a finished child hands back, and `fan_out_cut` is
what a cut does to the children still running: wait, stop, adopt, and the note
that hands the caller their handles.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import TYPE_CHECKING, TypedDict, cast

from zrb.config.config import CFG
from zrb.llm.capabilities.tool.delegate import runner
from zrb.llm.capabilities.tool.delegate.fan_out_child import run_child_task
from zrb.llm.capabilities.tool.delegate.fan_out_cut import (
    adopt_running_child,
    create_cut_waiter,
    format_moved_siblings_note,
    format_moved_to_background_note,
    has_run_finished,
    stop_child_runs,
    stop_cut_waiter,
    wait_for_children,
)
from zrb.llm.capabilities.tool.delegate.fan_out_report import format_child_report
from zrb.llm.capabilities.tool.delegate.runner import AgentTaskResult
from zrb.llm.contracts.shared.agent_state import get_current_ui
from zrb.llm.contracts.shared.ambient_state import (
    get_current_tool_session,
    get_session_ownership_key,
)
from zrb.llm.presentation.ui.buffered.ui import BufferedUI
from zrb.llm.presentation.ui.fallback.resolution import resolve_ui

if TYPE_CHECKING:
    from zrb.llm.contracts.shared.delegation_api import SubAgentManagerAPI
    from zrb.llm.presentation.ui.any_ui import AnyUI


FAN_OUT_LABEL = "fan-out"


class DelegationTask(TypedDict, total=False):
    """One fan-out entry, validated by ``get_batch_spec_error`` before dispatch."""

    agent_name: str
    deliverable: str
    task: str
    non_goals: list[str]
    additional_context: str
    isolate_worktree: bool


def get_batch_spec_error(tasks: Sequence[Mapping[str, object]]) -> str | None:
    """Reject a fan-out whose task dicts are missing keys or carry a bad `non_goals`.

    `non_goals` is checked for its type because a string there would be walked
    character by character as if each were a separate limit.
    """
    required = ("agent_name", "deliverable", "task", "non_goals")
    for idx, spec in enumerate(tasks):
        missing = [k for k in required if k not in spec]
        if missing:
            return (
                f"Error: tasks[{idx}] missing required keys: {missing}. "
                "[SYSTEM SUGGESTION]: every task needs agent_name, "
                "deliverable, task, and non_goals (list; [] allowed)."
            )
        non_goals = spec["non_goals"]
        if not isinstance(non_goals, list) or not all(
            isinstance(item, str) for item in non_goals
        ):
            return (
                f"Error: tasks[{idx}].non_goals must be a list of strings, "
                f"got {type(non_goals).__name__}. [SYSTEM SUGGESTION]: pass "
                'non_goals as a JSON array, e.g. ["do not touch X"], or [] '
                "for none."
            )
    return None


async def run_single_delegation(
    agent_name: str,
    deliverable: str,
    non_goals: list[str],
    task: str,
    additional_context: str,
    sub_agent_manager: SubAgentManagerAPI,
    buffered_ui: BufferedUI,
) -> str:
    """Run one sub-agent for this turn, or adopt it into the background on cut."""
    run = asyncio.ensure_future(
        runner.run_agent_task(
            agent_name=agent_name,
            deliverable=deliverable,
            non_goals=non_goals,
            task=task,
            additional_context=additional_context,
            sub_agent_manager=sub_agent_manager,
            ui=buffered_ui,
        )
    )
    cut_wait = create_cut_waiter()
    try:
        finished = await has_run_finished(run, cut_wait)
    except asyncio.CancelledError:
        await stop_child_runs([run])
        raise
    finally:
        await stop_cut_waiter(cut_wait)

    if not finished:
        return format_moved_to_background_note(
            adopt_running_child(run, buffered_ui, agent_name), agent_name
        )
    task_result: AgentTaskResult = run.result()
    if not task_result.success:
        return f"Error: {task_result.error}"
    label = buffered_ui.label or f"[{agent_name}]"
    return f"{label} completed:\n\n{task_result.result}"


async def run_parallel_delegations(
    tasks: list[dict[str, object]],
    sub_agent_manager: SubAgentManagerAPI,
    *,
    parent_ui: AnyUI | None = None,
    detached: bool = False,
) -> str:
    """Run several sub-agent tasks concurrently and return combined reports."""
    error = get_batch_spec_error(tasks)
    if error is not None:
        return error
    specs = cast("list[DelegationTask]", tasks)

    resolved_parent_ui = parent_ui or resolve_ui(get_current_ui())
    ui_lock = asyncio.Lock()
    max_parallel = CFG.LLM_MAX_PARALLEL_DELEGATIONS
    semaphore = asyncio.Semaphore(max_parallel) if max_parallel > 0 else None

    # One buffer and one Task per delegation so a cut can adopt still-running
    # children without cancelling siblings.
    buffered_uis = [_create_fan_out_buffer(resolved_parent_ui, ui_lock) for _ in specs]
    runs = [
        asyncio.ensure_future(
            _run_fan_out_task(spec, buffered_ui, sub_agent_manager, semaphore)
        )
        for spec, buffered_ui in zip(specs, buffered_uis)
    ]
    cut_wait = None if detached else create_cut_waiter()
    try:
        await wait_for_children(runs, cut_wait)
    except asyncio.CancelledError:
        await stop_child_runs(runs)
        raise
    finally:
        await stop_cut_waiter(cut_wait)

    if detached:
        _flush_fan_out_buffers(buffered_uis)
    agent_names = [spec.get("agent_name", "") for spec in specs]
    return "\n\n".join(_format_fan_out_reports(agent_names, buffered_uis, runs))


async def run_parallel_outcome(
    run_batch: Callable[[], Awaitable[str]],
) -> AgentTaskResult:
    """Wrap a validated detached fan-out in the result shape the handle registry reads."""
    return AgentTaskResult(FAN_OUT_LABEL, await run_batch(), None)


async def _run_fan_out_task(
    task_spec: DelegationTask,
    buffered_ui: BufferedUI,
    sub_agent_manager: SubAgentManagerAPI,
    semaphore: asyncio.Semaphore | None,
) -> AgentTaskResult:
    """Gate one fan-out task through *semaphore* when concurrency is bounded."""
    if semaphore is None:
        return await run_child_task(task_spec, buffered_ui, sub_agent_manager)
    async with semaphore:
        return await run_child_task(task_spec, buffered_ui, sub_agent_manager)


def _create_fan_out_buffer(parent_ui: AnyUI, ui_lock: asyncio.Lock) -> BufferedUI:
    """Build one fanned-out delegation's output buffer before starting its task."""
    return BufferedUI(
        parent_ui,
        shared_lock=ui_lock,
        session_id=get_session_ownership_key(get_current_tool_session()),
    )


def _flush_fan_out_buffers(buffered_uis: list[BufferedUI]) -> None:
    """Move a detached batch's child transcripts into the handle's buffer."""
    for buffered_ui in buffered_uis:
        buffered_ui.flush_to_parent()


def _format_fan_out_reports(
    agent_names: list[str],
    buffered_uis: list[BufferedUI],
    runs: list[asyncio.Task],
) -> list[str]:
    """Build one report per finished delegation, then one handle summary for moved siblings."""
    reports = [
        format_child_report(agent_name, run)
        for agent_name, run in zip(agent_names, runs)
        if run.done()
    ]
    moved = [
        (adopt_running_child(run, buffered_ui, agent_name), agent_name)
        for agent_name, buffered_ui, run in zip(agent_names, buffered_uis, runs)
        if not run.done()
    ]
    if moved:
        reports.append(format_moved_siblings_note(moved, len(runs)))
    return reports
