"""One child of a fan-out: run it inside the worktree it asked for."""

from __future__ import annotations

from typing import TYPE_CHECKING

from zrb.llm.capabilities.tool.delegate import runner
from zrb.llm.capabilities.tool.delegate.fan_out_isolation import (
    enter_task_worktree,
    settle_task_worktree,
)
from zrb.llm.capabilities.tool.delegate.runner import AgentTaskResult
from zrb.llm.presentation.ui.buffered.ui import BufferedUI

if TYPE_CHECKING:
    from zrb.llm.capabilities.tool.delegate.fan_out import DelegationTask
    from zrb.llm.contracts.shared.delegation_api import SubAgentManagerAPI


async def run_child_task(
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
        base_sha, worktree_path, enter_error = await enter_task_worktree(agent_name)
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
            await settle_task_worktree(worktree_path, base_sha, result)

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
