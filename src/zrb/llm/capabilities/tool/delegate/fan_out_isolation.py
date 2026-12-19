"""The worktree one fan-out child asks for, and how it is settled afterwards."""

from __future__ import annotations

import os

from zrb.config.config import CFG
from zrb.llm.capabilities.tool.delegate.git_probe import (
    get_current_head_sha,
    has_worktree_changes,
    has_worktree_new_commits,
)
from zrb.llm.capabilities.tool.delegate.runner import AgentTaskResult
from zrb.llm.capabilities.tool.delegate.worktree import enter_worktree, exit_worktree
from zrb.llm.contracts.shared.ambient_state import (
    get_active_worktree,
    set_active_worktree,
)
from zrb.util.string.name import get_random_name


async def enter_task_worktree(agent_name: str) -> tuple[str, str, str]:
    """Create a uniquely named worktree for one fan-out task; return (base_sha, path, msg)."""
    base_sha = await get_current_head_sha(os.getcwd())
    branch_name = (
        f"delegate-{agent_name}-{get_random_name(separator='-', add_random_digit=True)}"
    )
    # The child inherits the parent's active worktree; blank it so a failed
    # enter reports "" instead of the parent's path, which the caller would run
    # in and then delete.
    parent_worktree = get_active_worktree()
    set_active_worktree("")
    try:
        enter_msg = await enter_worktree(branch_name=branch_name)
    except BaseException:
        set_active_worktree(parent_worktree)
        raise
    worktree_path = get_active_worktree()
    if not worktree_path:
        set_active_worktree(parent_worktree)
    return base_sha, worktree_path, enter_msg


async def settle_task_worktree(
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
