"""Synchronous delegation, parallel fan-out, worktree isolation, and cut adoption."""

from __future__ import annotations

import asyncio
import os
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import TYPE_CHECKING, TypedDict, cast

from zrb.config.config import CFG
from zrb.llm.capabilities.tool.delegate import runner
from zrb.llm.capabilities.tool.delegate.background import (
    get_background_registry,
    register_background_handle,
)
from zrb.llm.capabilities.tool.delegate.git_probe import (
    get_current_head_sha,
    has_worktree_changes,
    has_worktree_new_commits,
)
from zrb.llm.capabilities.tool.delegate.runner import AgentTaskResult
from zrb.llm.capabilities.tool.delegate.worktree import enter_worktree, exit_worktree
from zrb.llm.contracts.shared.agent_state import get_current_ui
from zrb.llm.contracts.shared.ambient_state import (
    get_active_worktree,
    get_current_tool_session,
    get_session_ownership_key,
)
from zrb.llm.contracts.shared.shell_cut import get_run_shell_cut_signal
from zrb.llm.presentation.ui.buffered.ui import BufferedUI
from zrb.llm.presentation.ui.fallback.resolution import resolve_ui
from zrb.util.string.name import get_random_name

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
    """Reject a fan-out whose task dicts are missing required keys."""
    required = ("agent_name", "deliverable", "task", "non_goals")
    for idx, spec in enumerate(tasks):
        missing = [k for k in required if k not in spec]
        if missing:
            return (
                f"Error: tasks[{idx}] missing required keys: {missing}. "
                "[SYSTEM SUGGESTION]: every task needs agent_name, "
                "deliverable, task, and non_goals (list; [] allowed)."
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
    cut_wait = _create_cut_waiter()
    try:
        finished = await _has_run_finished(run, cut_wait)
    except asyncio.CancelledError:
        await _stop_runs([run])
        raise
    finally:
        await _stop_waiter(cut_wait)

    if not finished:
        return _format_moved_to_background_note(
            _adopt_delegation(run, buffered_ui, agent_name), agent_name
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
    cut_wait = None if detached else _create_cut_waiter()
    try:
        await _wait_for_runs(runs, cut_wait)
    except asyncio.CancelledError:
        await _stop_runs(runs)
        raise
    finally:
        await _stop_waiter(cut_wait)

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
        return await _execute_fan_out_task(task_spec, buffered_ui, sub_agent_manager)
    async with semaphore:
        return await _execute_fan_out_task(task_spec, buffered_ui, sub_agent_manager)


async def _execute_fan_out_task(
    task_spec: DelegationTask,
    buffered_ui: BufferedUI,
    sub_agent_manager: SubAgentManagerAPI,
) -> AgentTaskResult:
    """Execute one fan-out task, entering and cleaning up an isolated worktree if requested."""
    agent_name = task_spec.get("agent_name", "")
    deliverable = task_spec.get("deliverable", "")
    task = task_spec.get("task", "")
    non_goals = task_spec.get("non_goals", []) or []
    additional_context = task_spec.get("additional_context", "")
    isolate = bool(task_spec.get("isolate_worktree", False))

    base_sha = ""
    worktree_path = ""
    if isolate:
        base_sha, worktree_path, enter_error = await _enter_isolated_worktree(
            agent_name
        )
        if not worktree_path:
            return AgentTaskResult(
                buffered_ui.label or f"[{agent_name}]", None, enter_error
            )

    result: AgentTaskResult | None = None
    try:
        result = await runner.run_agent_task(
            agent_name=agent_name,
            deliverable=deliverable,
            non_goals=non_goals,
            task=task,
            additional_context=additional_context,
            sub_agent_manager=sub_agent_manager,
            ui=buffered_ui,
            flush_ui=False,
            yolo=None,
        )
    finally:
        if isolate and worktree_path:
            await _cleanup_isolated_worktree(worktree_path, base_sha, result)

    if result is None:
        raise RuntimeError(
            f"the {agent_name} sub-agent answered no result; a failed run is "
            "reported as a result, not as None"
        )
    return AgentTaskResult(
        buffered_ui.label or f"[{agent_name}]",
        result.result,
        result.error,
    )


async def _enter_isolated_worktree(agent_name: str) -> tuple[str, str, str]:
    """Create a uniquely named worktree for one fan-out task; return (base_sha, path, msg)."""
    base_sha = await get_current_head_sha(os.getcwd())
    branch_name = (
        f"delegate-{agent_name}-{get_random_name(separator='-', add_random_digit=True)}"
    )
    enter_msg = await enter_worktree(branch_name=branch_name)
    return base_sha, get_active_worktree(), enter_msg


async def _cleanup_isolated_worktree(
    worktree_path: str,
    base_sha: str,
    result: AgentTaskResult | None,
) -> None:
    """Remove a clean worktree or annotate *result* when changes or cleanup errors remain."""
    # Never let cleanup failure escape and abort sibling tasks.
    try:
        dirty = await has_worktree_changes(worktree_path)
        new_commits = await has_worktree_new_commits(worktree_path, base_sha)
        if dirty or new_commits:
            if result is not None and result.success and result.result:
                result.result += (
                    f"\n\n(Worktree left in place for review: {worktree_path})"
                )
        else:
            await exit_worktree(worktree_path)
    except Exception as e:  # noqa: BLE001
        CFG.LOGGER.debug(f"Worktree cleanup failed for {worktree_path}: {e}")
        if result is not None and result.success and result.result:
            result.result += (
                "\n\n(Worktree cleanup failed — left in place for "
                f"manual review: {worktree_path}: {e})"
            )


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
        _format_fan_out_report(agent_name, run)
        for agent_name, run in zip(agent_names, runs)
        if run.done()
    ]
    moved = [
        (_adopt_delegation(run, buffered_ui, agent_name), agent_name)
        for agent_name, buffered_ui, run in zip(agent_names, buffered_uis, runs)
        if not run.done()
    ]
    if moved:
        reports.append(_format_moved_siblings_note(moved, len(runs)))
    return reports


def _format_fan_out_report(agent_name: str, run: asyncio.Task) -> str:
    """Format one finished delegation's report without letting one error fail siblings."""
    if run.cancelled():
        return f"[{agent_name}] Error: cancelled"
    error = run.exception()
    if error is not None:
        return f"[{agent_name}] Error: {error}"
    result: AgentTaskResult = run.result()
    if not result.success:
        return f"{result.agent_name} Error: {result.error}"
    indented_result = "\n".join(
        ["  " + line for line in (result.result or "").splitlines()]
    )
    return f"{result.agent_name} completed:\n{indented_result}"


def _create_cut_waiter() -> asyncio.Task | None:
    """Return a task that completes on cut signal for the current generation, or None."""
    cut = get_run_shell_cut_signal()
    if cut is None:
        return None
    return asyncio.ensure_future(cut.wait_for_cut(cut.generation))


async def _stop_waiter(waiter: asyncio.Task | None) -> None:
    """Cancel an unneeded waiter and suppress its cancellation."""
    if waiter is None or waiter.done():
        return
    waiter.cancel()
    await asyncio.gather(waiter, return_exceptions=True)


async def _stop_runs(runs: list[asyncio.Task]) -> None:
    """Cancel delegations whose parent turn is being cancelled."""
    for run in runs:
        run.cancel()
    await asyncio.gather(*runs, return_exceptions=True)


async def _has_run_finished(run: asyncio.Task, cut_wait: asyncio.Task | None) -> bool:
    """Whether *run* finished before *cut_wait* asked this turn to move on."""
    if cut_wait is None:
        await asyncio.wait({run})
        return True
    done, _ = await asyncio.wait({run, cut_wait}, return_when=asyncio.FIRST_COMPLETED)
    return run in done


async def _wait_for_runs(
    runs: list[asyncio.Task], cut_wait: asyncio.Task | None
) -> None:
    """Wait for every run, or return early when *cut_wait* fires."""
    pending = set(runs)
    while pending:
        waiters = pending if cut_wait is None else pending | {cut_wait}
        done, _ = await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)
        if cut_wait is not None and cut_wait in done:
            return
        pending -= done


def _adopt_delegation(
    run: asyncio.Task, buffered_ui: BufferedUI, agent_name: str
) -> str:
    """Hand a still-running delegation to the background registry and return its handle."""
    handle = get_random_name(separator="-", add_random_digit=True)
    get_background_registry().adopt(
        handle, agent_name, run, buffered_ui, buffered_ui.session_id
    )
    register_background_handle(handle)
    return handle


def _format_moved_to_background_note(handle: str, agent_name: str) -> str:
    """Report a delegation moved to the background and how to collect it."""
    call = f"GetDelegationResult(handle='{handle}'"
    return (
        f"Handle: {handle}\n"
        "[SYSTEM SUGGESTION]: The user sent a message that needs this turn while "
        f"the sub-agent '{agent_name}' was running, so the delegation was moved "
        f"to the background as '{handle}' instead of holding the turn. Read the "
        "message first. It was NOT cancelled, and the work it has already done "
        f"is not lost. Call {call}) to read what it has produced so far, {call}, "
        f"wait=30) to block for it, or {call}, kill=True) to stop it. Do not "
        "delegate the same work again: that starts a second copy."
    )


def _format_moved_siblings_note(moved: list[tuple[str, str]], total: int) -> str:
    """Report fanned-out sub-agents moved to the background, one handle each."""
    listing = ", ".join(f"'{handle}' ({agent_name})" for handle, agent_name in moved)
    calls = ", ".join(f"GetDelegationResult(handle='{handle}')" for handle, _ in moved)
    return (
        f"Handles: {listing}\n"
        "[SYSTEM SUGGESTION]: The user sent a message that needs this turn while "
        f"{len(moved)} of the {total} sub-agents in this fan-out were still "
        "running, so those were moved to the background instead of holding the "
        "turn. Read the message first. None was cancelled, and the work they "
        f"have already done is not lost. Call {calls} to collect each result as "
        "it finishes (wait=N blocks for one, kill=True stops it). Do not "
        "delegate the same work again: that starts a second copy."
    )
