"""A relative path belongs to the worktree this turn entered.

`EnterWorktree` used to be advice: it set a state no file or shell tool read, so
a relative write landed in the checkout the worktree was opened to leave alone.
"""

import asyncio
import os
from pathlib import Path

import pytest

from zrb.llm.capabilities.permission import Capability
from zrb.llm.capabilities.sandbox import SandboxPolicy, current_sandbox_policy
from zrb.llm.capabilities.tool.file import read_file, write_file
from zrb.llm.capabilities.tool.file.observation import clear_observed
from zrb.llm.capabilities.tool.shell import run_shell_command
from zrb.llm.contracts.shared.ambient_state import (
    resolve_worktree_path,
    set_active_worktree,
)
from zrb.llm.engine.agent.gates import sandbox_gate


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


@pytest.fixture
def guarded_worktree(tmp_path):
    """A worktree whose own `secrets/` directory is a deny-read root."""
    path = tmp_path / "worktree"
    (path / "secrets").mkdir(parents=True)
    (path / "secrets" / "key.txt").write_text("hunter2", encoding="utf-8")
    policy = SandboxPolicy(
        enabled=True,
        writable_paths=(str(path),),
        deny_read_paths=(str(path / "secrets"),),
    )
    set_active_worktree(str(path))
    clear_observed()
    token = current_sandbox_policy.set(policy)
    yield path
    current_sandbox_policy.reset(token)
    set_active_worktree("")
    clear_observed()


def test_the_sandbox_judges_a_relative_read_where_the_tool_opens_it(
    guarded_worktree,
):
    """The gate and the tool must name one path.

    A relative path was checked under the process's directory and opened under
    the worktree, so a deny-read root inside a worktree was authorised by a
    spelling that pointed somewhere else.
    """
    blocked = sandbox_gate("Read", Capability.READ, {"path": "secrets/key.txt"})
    assert blocked is not None
    assert "protected directory" in str(blocked.return_value)


def test_the_sandbox_judges_a_relative_write_where_the_tool_opens_it(
    guarded_worktree,
):
    blocked = sandbox_gate("Write", Capability.EDIT, {"path": "secrets/key.txt"})
    assert blocked is not None
    assert "secrets" in str(blocked.return_value)
    assert (guarded_worktree / "secrets" / "key.txt").read_text(
        encoding="utf-8"
    ) == "hunter2"


def test_a_relative_path_outside_the_deny_root_is_still_allowed(guarded_worktree):
    assert sandbox_gate("Read", Capability.READ, {"path": "notes.md"}) is None


def test_a_joined_glob_pattern_is_judged_under_the_worktree(guarded_worktree):
    blocked = sandbox_gate(
        "Glob", Capability.READ, {"path": "secrets", "pattern": "key.txt"}
    )
    assert blocked is not None
    assert "protected directory" in str(blocked.return_value)
