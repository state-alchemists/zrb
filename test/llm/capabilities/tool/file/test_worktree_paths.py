"""A relative path belongs to the worktree this turn entered.

`EnterWorktree` used to be advice: it set a state no file or shell tool read, so
a relative write landed in the checkout the worktree was opened to leave alone.
"""

import asyncio
import os
from pathlib import Path

import pytest

from zrb.llm.capabilities.tool.file import read_file, write_file
from zrb.llm.capabilities.tool.file.observation import clear_observed
from zrb.llm.capabilities.tool.shell import run_shell_command
from zrb.llm.contracts.shared.ambient_state import (
    resolve_worktree_path,
    set_active_worktree,
)


@pytest.fixture
def worktree(tmp_path):
    """An active worktree, cleared afterwards."""
    path = tmp_path / "worktree"
    path.mkdir()
    set_active_worktree(str(path))
    clear_observed()
    yield path
    set_active_worktree("")
    clear_observed()


def test_relative_path_resolves_against_the_worktree(worktree):
    assert resolve_worktree_path("notes.md") == str(worktree / "notes.md")


def test_absolute_path_is_left_alone(worktree, tmp_path):
    outside = tmp_path / "elsewhere.md"
    assert resolve_worktree_path(str(outside)) == str(outside)


def test_no_worktree_keeps_the_process_directory(tmp_path, monkeypatch):
    set_active_worktree("")
    monkeypatch.chdir(tmp_path)
    assert resolve_worktree_path("notes.md") == str(tmp_path / "notes.md")


def test_write_and_read_follow_the_worktree(worktree):
    asyncio.run(write_file("notes.md", "hello"))
    assert (worktree / "notes.md").read_text(encoding="utf-8") == "hello"
    assert not Path("notes.md").exists()
    assert "hello" in str(asyncio.run(read_file("notes.md")))


def test_shell_starts_in_the_worktree(worktree):
    result = asyncio.run(run_shell_command("pwd -P"))
    assert os.path.realpath(str(worktree)) in result
