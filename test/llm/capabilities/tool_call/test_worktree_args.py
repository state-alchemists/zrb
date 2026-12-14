"""What the approval prompt shows once a worktree is active.

The gate judges the path the tool will open, so a prompt naming only the
spelling asks a reader to approve a file they cannot see.
"""

import pytest

from zrb.llm.capabilities.tool_call.worktree_args import with_worktree_paths
from zrb.llm.contracts.shared.ambient_state import set_active_worktree


@pytest.fixture
def worktree(tmp_path):
    path = tmp_path / "worktree"
    path.mkdir()
    set_active_worktree(str(path))
    yield path
    set_active_worktree("")


def test_a_relative_path_is_shown_where_it_lands(worktree):
    shown = with_worktree_paths({"path": "notes.md", "content": "hi"})
    assert shown["path"] == str(worktree / "notes.md")
    assert shown["content"] == "hi"


def test_without_a_worktree_the_arguments_are_shown_as_written():
    args = {"path": "notes.md"}
    assert with_worktree_paths(args) is args


def test_an_absolute_path_is_shown_as_written(worktree, tmp_path):
    outside = str(tmp_path / "elsewhere.md")
    assert with_worktree_paths({"path": outside})["path"] == outside


def test_arguments_that_are_not_a_mapping_are_left_alone(worktree):
    assert with_worktree_paths("path=notes.md") == "path=notes.md"
