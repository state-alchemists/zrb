from unittest import mock

import pytest

from zrb.builtin.git import commands as git_module
from zrb.context.shared_context import SharedContext
from zrb.git.diff_model import DiffResult
from zrb.session.session import Session


async def _coro(val=None):
    return val


@pytest.fixture
def mock_print():
    return mock.MagicMock()


@pytest.fixture(autouse=True)
def mock_worktrees():
    with mock.patch(
        "zrb.builtin.git.commands.get_worktrees",
        new=mock.MagicMock(side_effect=lambda *a, **k: _coro({})),
    ):
        yield


@pytest.fixture
def session(mock_print):
    shared_ctx = SharedContext(print_fn=mock_print)
    return Session(shared_ctx=shared_ctx, state_logger=mock.MagicMock())


@pytest.mark.asyncio
async def test_get_git_diff_all_types(session, mock_print):
    """Test get_git_diff includes all file types by default."""
    diff_result = DiffResult(
        created=["new.txt"], updated=["modified.py"], removed=["old.log"]
    )

    with (
        mock.patch(
            "zrb.builtin.git.commands.get_repo_dir",
            new=mock.MagicMock(side_effect=lambda *a, **k: _coro("/fake/repo")),
        ),
        mock.patch(
            "zrb.builtin.git.commands.get_diff",
            new=mock.MagicMock(side_effect=lambda *a, **k: _coro(diff_result)),
        ) as mock_get_diff,
    ):

        get_diff_task = git_module.get_git_diff

        result = await get_diff_task.async_run(
            session=session,
            kwargs={
                "source": "main",
                "current": "HEAD",
                "created": True,
                "removed": True,
                "updated": True,
            },
        )

        mock_get_diff.assert_called_with(
            "/fake/repo", "main", "HEAD", print_method=mock.ANY
        )
        assert "new.txt" in result
        assert "modified.py" in result
        assert "old.log" in result


@pytest.mark.asyncio
async def test_get_git_diff_only_created(session, mock_print):
    """Test get_git_diff includes only created files when specified."""
    diff_result = DiffResult(
        created=["new.txt"], updated=["modified.py"], removed=["old.log"]
    )

    with (
        mock.patch(
            "zrb.builtin.git.commands.get_repo_dir",
            new=mock.MagicMock(side_effect=lambda *a, **k: _coro("/fake/repo")),
        ),
        mock.patch(
            "zrb.builtin.git.commands.get_diff",
            new=mock.MagicMock(side_effect=lambda *a, **k: _coro(diff_result)),
        ) as mock_get_diff,
    ):

        get_diff_task = git_module.get_git_diff

        result = await get_diff_task.async_run(
            session=session,
            kwargs={
                "source": "main",
                "current": "HEAD",
                "created": True,
                "removed": False,
                "updated": False,
            },
        )

        mock_get_diff.assert_called_with(
            "/fake/repo", "main", "HEAD", print_method=mock.ANY
        )
        assert result == "new.txt"
        assert "modified.py" not in result
        assert "old.log" not in result


@pytest.mark.asyncio
async def test_get_git_diff_no_changes(session, mock_print):
    """Test get_git_diff when there are no changes."""
    diff_result = DiffResult(created=[], updated=[], removed=[])

    with (
        mock.patch(
            "zrb.builtin.git.commands.get_repo_dir",
            new=mock.MagicMock(side_effect=lambda *a, **k: _coro("/fake/repo")),
        ),
        mock.patch(
            "zrb.builtin.git.commands.get_diff",
            new=mock.MagicMock(side_effect=lambda *a, **k: _coro(diff_result)),
        ) as mock_get_diff,
    ):

        get_diff_task = git_module.get_git_diff

        result = await get_diff_task.async_run(
            session=session,
            kwargs={
                "source": "main",
                "current": "HEAD",
                "created": True,
                "removed": True,
                "updated": True,
            },
        )

        mock_get_diff.assert_called_with(
            "/fake/repo", "main", "HEAD", print_method=mock.ANY
        )
        assert result == ""


@pytest.mark.asyncio
async def test_prune_local_branches_deletes_merged_non_protected(session, mock_print):
    """Test prune_local_branches deletes merged branches other than main/master/current."""
    branches = ["main", "master", "current-branch", "feature-a", "fix-b"]
    current_branch = "current-branch"

    with (
        mock.patch(
            "zrb.builtin.git.commands.get_repo_dir",
            new=mock.MagicMock(side_effect=lambda *a, **k: _coro("/fake/repo")),
        ),
        mock.patch(
            "zrb.builtin.git.commands.get_branches",
            new=mock.MagicMock(side_effect=lambda *a, **k: _coro(branches)),
        ) as mock_get_branches,
        mock.patch(
            "zrb.builtin.git.commands.get_current_branch",
            new=mock.MagicMock(side_effect=lambda *a, **k: _coro(current_branch)),
        ) as mock_get_current_branch,
        mock.patch(
            "zrb.builtin.git.commands.is_branch_merged",
            new=mock.MagicMock(side_effect=lambda *a, **k: _coro(True)),
        ) as mock_is_branch_merged,
        mock.patch(
            "zrb.builtin.git.commands.delete_branch",
            new=mock.MagicMock(side_effect=lambda *a, **k: _coro()),
        ) as mock_delete_branch,
    ):

        prune_task = git_module.prune_local_branches

        await prune_task.async_run(
            session=session, kwargs={"preserved_branch": "master,main,dev,develop"}
        )

        mock_get_branches.assert_called_with("/fake/repo", print_method=mock.ANY)
        mock_get_current_branch.assert_called_with("/fake/repo", print_method=mock.ANY)

        # Check that is_branch_merged was called for 'feature-a' and 'fix-b'
        mock_is_branch_merged.assert_any_call(
            "/fake/repo", "feature-a", print_method=mock.ANY
        )
        mock_is_branch_merged.assert_any_call(
            "/fake/repo", "fix-b", print_method=mock.ANY
        )

        # Check that delete_branch was called for 'feature-a' and 'fix-b'
        mock_delete_branch.assert_any_call(
            "/fake/repo", "feature-a", print_method=mock.ANY
        )
        mock_delete_branch.assert_any_call("/fake/repo", "fix-b", print_method=mock.ANY)


@pytest.mark.asyncio
async def test_prune_local_branches_removes_merged_worktree(session, mock_print):
    branches = ["main", "feature-a"]

    with (
        mock.patch(
            "zrb.builtin.git.commands.get_repo_dir",
            new=mock.MagicMock(side_effect=lambda *a, **k: _coro("/fake/repo")),
        ),
        mock.patch(
            "zrb.builtin.git.commands.get_branches",
            new=mock.MagicMock(side_effect=lambda *a, **k: _coro(branches)),
        ),
        mock.patch(
            "zrb.builtin.git.commands.get_current_branch",
            new=mock.MagicMock(side_effect=lambda *a, **k: _coro("main")),
        ),
        mock.patch(
            "zrb.builtin.git.commands.get_worktrees",
            new=mock.MagicMock(
                side_effect=lambda *a, **k: _coro(
                    {
                        "main": ["/fake/repo"],
                        "feature-a": [
                            "/fake/repo/.zrb/worktree/feature-a",
                            "/fake/repo/.zrb/worktree/feature-a-copy",
                        ],
                    }
                )
            ),
        ) as mock_get_worktrees,
        mock.patch(
            "zrb.builtin.git.commands.is_branch_merged",
            new=mock.MagicMock(side_effect=lambda *a, **k: _coro(True)),
        ),
        mock.patch(
            "zrb.builtin.git.commands.remove_worktree",
            new=mock.MagicMock(side_effect=lambda *a, **k: _coro()),
        ) as mock_remove_worktree,
        mock.patch(
            "zrb.builtin.git.commands.delete_branch",
            new=mock.MagicMock(side_effect=lambda *a, **k: _coro()),
        ) as mock_delete_branch,
    ):
        await git_module.prune_local_branches.async_run(
            session=session, kwargs={"preserved_branch": "main"}
        )

    mock_get_worktrees.assert_called_once_with("/fake/repo", print_method=mock.ANY)
    assert mock_remove_worktree.call_args_list == [
        mock.call(
            "/fake/repo", "/fake/repo/.zrb/worktree/feature-a", print_method=mock.ANY
        ),
        mock.call(
            "/fake/repo",
            "/fake/repo/.zrb/worktree/feature-a-copy",
            print_method=mock.ANY,
        ),
    ]
    mock_delete_branch.assert_called_once_with(
        "/fake/repo", "feature-a", print_method=mock.ANY
    )


@pytest.mark.asyncio
async def test_prune_local_branches_skips_non_merged(session, mock_print):
    """Test prune_local_branches skips branches not merged to HEAD."""
    branches = ["main", "feature-a", "feature-b"]
    current_branch = "main"

    async def _is_merged_side_effect(repo_dir, branch_name, **kwargs):
        # feature-a is merged, feature-b is not
        return branch_name == "feature-a"

    with (
        mock.patch(
            "zrb.builtin.git.commands.get_repo_dir",
            new=mock.MagicMock(side_effect=lambda *a, **k: _coro("/fake/repo")),
        ),
        mock.patch(
            "zrb.builtin.git.commands.get_branches",
            new=mock.MagicMock(side_effect=lambda *a, **k: _coro(branches)),
        ),
        mock.patch(
            "zrb.builtin.git.commands.get_current_branch",
            new=mock.MagicMock(side_effect=lambda *a, **k: _coro(current_branch)),
        ),
        mock.patch(
            "zrb.builtin.git.commands.is_branch_merged",
            new=mock.MagicMock(side_effect=_is_merged_side_effect),
        ),
        mock.patch(
            "zrb.builtin.git.commands.delete_branch",
            new=mock.MagicMock(side_effect=lambda *a, **k: _coro()),
        ) as mock_delete_branch,
    ):

        prune_task = git_module.prune_local_branches

        await prune_task.async_run(
            session=session, kwargs={"preserved_branch": "master,main,dev,develop"}
        )

        # Check that delete_branch was called only for 'feature-a' (merged)
        mock_delete_branch.assert_any_call(
            "/fake/repo", "feature-a", print_method=mock.ANY
        )
        # delete_branch should NOT be called for 'feature-b' (not merged)
        mock_delete_branch.assert_called_once()


@pytest.mark.asyncio
async def test_prune_local_branches_handles_delete_error(session, mock_print):
    """Test prune_local_branches logs error if deletion fails."""
    branches = ["main", "feature-a"]
    current_branch = "main"

    async def _fail(*a, **k):
        raise Exception("Deletion failed")

    with (
        mock.patch(
            "zrb.builtin.git.commands.get_repo_dir",
            new=mock.MagicMock(side_effect=lambda *a, **k: _coro("/fake/repo")),
        ),
        mock.patch(
            "zrb.builtin.git.commands.get_branches",
            new=mock.MagicMock(side_effect=lambda *a, **k: _coro(branches)),
        ),
        mock.patch(
            "zrb.builtin.git.commands.get_current_branch",
            new=mock.MagicMock(side_effect=lambda *a, **k: _coro(current_branch)),
        ),
        mock.patch(
            "zrb.builtin.git.commands.is_branch_merged",
            new=mock.MagicMock(side_effect=lambda *a, **k: _coro(True)),
        ),
        mock.patch(
            "zrb.builtin.git.commands.delete_branch",
            new=mock.MagicMock(side_effect=_fail),
        ) as mock_delete_branch,
    ):

        prune_task = git_module.prune_local_branches

        await prune_task.async_run(
            session=session, kwargs={"preserved_branch": "master,main,dev,develop"}
        )

        mock_delete_branch.assert_any_call(
            "/fake/repo", "feature-a", print_method=mock.ANY
        )
