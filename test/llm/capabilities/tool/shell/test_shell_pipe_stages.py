"""A pipeline's exit code is its last stage's: `Shell` reports the others."""

import os
import shutil

import pytest

from zrb.llm.capabilities.tool.shell import run_shell_command
from zrb.llm.capabilities.tool.shell.command import process as process_mod


@pytest.mark.skipif(os.name != "posix", reason="PID tracking is POSIX-only")
@pytest.mark.parametrize("shell", ["bash", "zsh"])
@pytest.mark.asyncio
async def test_a_failed_pipe_stage_is_reported_beside_exit_code_zero(shell):
    """`pytest | tail` exits with `tail`'s status; the failure must not vanish."""
    if shutil.which(shell) is None:
        pytest.skip(f"needs {shell}")
    res = await run_shell_command("echo out; false | tail -1", shell=shell)
    assert "Exit Code: 0 (but a pipe stage failed: stage statuses 1 0" in res


@pytest.mark.skipif(os.name != "posix", reason="PID tracking is POSIX-only")
@pytest.mark.parametrize("shell", ["bash", "zsh"])
@pytest.mark.parametrize(
    "command",
    [
        "echo hi | cat",
        # `head` closing the pipe early kills the writer with SIGPIPE on purpose.
        "yes | head -1",
        "true",
    ],
)
@pytest.mark.asyncio
async def test_a_clean_pipeline_reports_a_plain_exit_code(shell, command):
    if shutil.which(shell) is None:
        pytest.skip(f"needs {shell}")
    res = await run_shell_command(command, shell=shell)
    assert "Exit Code: 0\n" in res


@pytest.mark.skipif(os.name != "posix", reason="PID tracking is POSIX-only")
@pytest.mark.asyncio
async def test_pipe_stage_line_does_not_become_a_background_pid():
    res = await run_shell_command("false | true", shell="bash")
    assert "Background PIDs: (none)" in res


def test_prepare_command_records_stages_only_for_a_shell_that_keeps_them():
    bash, _ = process_mod.prepare_command("a | b", True, "bash")
    zsh, _ = process_mod.prepare_command("a | b", True, "/bin/zsh")
    sh, _ = process_mod.prepare_command("a | b", True, "sh")
    assert "${PIPESTATUS[*]}" in bash
    assert "${pipestatus[*]}" in zsh
    assert "STATUS" not in sh.upper().replace("PIPE-STAGES", "")
    assert "pipe-stages:" not in sh


@pytest.mark.skipif(os.name != "posix", reason="PID tracking is POSIX-only")
@pytest.mark.parametrize("shell", ["bash", "zsh"])
@pytest.mark.parametrize(
    "command, flagged",
    [
        # The last pipeline is the one checked, whatever precedes it in a chain.
        ("cd . && false | tail -1", True),
        ("true; false | tail -1", True),
        # A later command replaces the shell's status array: the limit is
        # stated in the tool's docstring, and this keeps it from drifting.
        ("false | tail -1; echo done", False),
    ],
)
@pytest.mark.asyncio
async def test_only_the_last_pipeline_of_a_command_is_checked(shell, command, flagged):
    if shutil.which(shell) is None:
        pytest.skip(f"needs {shell}")
    res = await run_shell_command(command, shell=shell)
    assert ("but a pipe stage failed" in res) is flagged
