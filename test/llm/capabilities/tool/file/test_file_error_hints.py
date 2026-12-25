"""The recovery hint a file tool gives names the tool and the path that fit."""

import asyncio
import os
import subprocess
from unittest.mock import AsyncMock, MagicMock

import pytest

from zrb.llm.capabilities.tool.file import (
    glob_files,
    list_files,
    read_file,
    remove_file,
)
from zrb.llm.capabilities.tool.file.search import search_files
from zrb.llm.capabilities.tool_call.tool_policy.read_file_validation import (
    read_file_validation_policy,
)
from zrb.llm.contracts.shared.ambient_state import set_active_worktree


def test_search_in_a_missing_relative_path_warns_about_the_current_directory():
    result = search_files("needle", path="no-such-dir-zrb/sub")
    assert "relative path resolves against the current directory" in result["error"]


def test_search_in_a_missing_absolute_path_names_the_nearest_existing_parent(tmp_path):
    missing = tmp_path / "gone" / "deeper"
    result = search_files("needle", path=str(missing))
    assert "relative path" not in result["error"]
    assert f"nearest directory that exists is {tmp_path}" in result["error"]


def test_rm_guard_names_the_listing_tool_that_exists(tmp_path):
    target = tmp_path / "unseen.txt"
    target.write_text("x")
    file_error = remove_file(str(target))
    dir_error = remove_file(str(tmp_path), recursive=True)
    assert "LS/Glob" in file_error
    assert "LS or Glob" in dir_error
    assert os.path.exists(target)
    assert "List" not in file_error and "List" not in dir_error


@pytest.fixture
def project(tmp_path, monkeypatch):
    """A git project, with the process standing in a subdirectory of it."""
    root = tmp_path / "proj"
    (root / "src" / "pkg" / "markdown").mkdir(parents=True)
    (root / "src" / "pkg" / "markdown" / "workflow.md").write_text("x")
    (root / "src" / "pkg" / "main.py").write_text("x")
    (root / "docs").mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    monkeypatch.chdir(root / "docs")
    set_active_worktree("")
    return root.resolve()


def test_read_reports_the_project_root_path_without_reading_it(project):
    result = asyncio.run(read_file("src/pkg/main.py"))

    assert "File not found" in result
    assert (
        f"relative to the project root: {project.joinpath('src', 'pkg', 'main.py')}"
        in result
    )


def test_read_suggests_a_moved_file_by_basename(project):
    result = asyncio.run(read_file("contracts/shared/workflow.md"))

    moved = project.joinpath("src", "pkg", "markdown", "workflow.md")
    assert f"Similar existing paths: {moved}" in result


def test_read_with_nothing_similar_keeps_the_plain_advice(project):
    result = asyncio.run(read_file("zzz/qqq.txt"))

    assert "Check the path." in result
    assert "Similar" not in result


def test_ls_and_glob_suggest_a_moved_directory(project):
    for result in (
        list_files("src/gone/markdown"),
        glob_files("*.md", "src/gone/markdown"),
    ):
        assert "Path does not exist" in result["error"]
        assert f"{project.joinpath('src', 'pkg', 'markdown')}" in result["error"]


def test_grep_reports_the_project_root_path(project):
    result = search_files("needle", path="src/pkg")

    assert (
        f"relative to the project root: {project.joinpath('src', 'pkg')}"
        in result["error"]
    )
    assert "relative path resolves against the current directory" in result["error"]


@pytest.mark.asyncio
async def test_the_read_policy_denial_names_the_project_root_path(project):
    call = MagicMock()
    call.tool_name = "Read"
    call.args = {"path": "src/pkg/main.py"}

    result = await read_file_validation_policy(MagicMock(), call, AsyncMock())

    assert (
        f"relative to the project root: {project.joinpath('src', 'pkg', 'main.py')}"
        in result.message
    )
