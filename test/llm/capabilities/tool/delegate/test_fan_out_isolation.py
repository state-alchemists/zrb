"""A fan-out child that cannot enter its worktree must not inherit the parent's."""

from unittest.mock import AsyncMock, patch

import pytest

from zrb.llm.capabilities.tool.delegate.fan_out_isolation import enter_task_worktree
from zrb.llm.contracts.shared.ambient_state import (
    get_active_worktree,
    set_active_worktree,
)

_PATCH = "zrb.llm.capabilities.tool.delegate.fan_out_isolation"


@pytest.fixture
def parent_worktree():
    set_active_worktree("/repo/.zrb/worktree/parent")
    yield "/repo/.zrb/worktree/parent"
    set_active_worktree("")


@pytest.mark.asyncio
async def test_a_failed_enter_reports_no_worktree_instead_of_the_parents(
    parent_worktree,
):
    # `enter_worktree` answers an error string and sets nothing on failure.
    with (
        patch(f"{_PATCH}.get_current_head_sha", AsyncMock(return_value="sha")),
        patch(
            f"{_PATCH}.enter_worktree",
            AsyncMock(return_value="Error: Not inside a git repository."),
        ),
    ):
        base_sha, path, message = await enter_task_worktree("researcher")

    assert path == ""  # the caller returns the error, and never settles the parent
    assert message.startswith("Error")
    assert base_sha == "sha"
    # The parent's own worktree stays active for the parent.
    assert get_active_worktree() == parent_worktree


@pytest.mark.asyncio
async def test_a_raising_enter_restores_the_parents_worktree(parent_worktree):
    with (
        patch(f"{_PATCH}.get_current_head_sha", AsyncMock(return_value="sha")),
        patch(f"{_PATCH}.enter_worktree", AsyncMock(side_effect=RuntimeError("boom"))),
    ):
        with pytest.raises(RuntimeError):
            await enter_task_worktree("researcher")

    assert get_active_worktree() == parent_worktree


@pytest.mark.asyncio
async def test_a_successful_enter_answers_the_new_worktree(parent_worktree):
    async def enter(branch_name):
        set_active_worktree("/repo/.zrb/worktree/child")
        return "Worktree created"

    with (
        patch(f"{_PATCH}.get_current_head_sha", AsyncMock(return_value="sha")),
        patch(f"{_PATCH}.enter_worktree", enter),
    ):
        _, path, _ = await enter_task_worktree("researcher")

    assert path == "/repo/.zrb/worktree/child"
