"""A pipeline's exit code is its last stage's: `Shell` reports the others."""

import os
import shutil
import tempfile

import pytest

from zrb.llm.capabilities.tool.shell import run_shell_command
from zrb.llm.capabilities.tool.shell.background import get_shell_background_registry
from zrb.llm.capabilities.tool.shell.command import process as process_mod
from zrb.llm.capabilities.tool.shell.command import run as run_mod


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
    bash, _ = process_mod.prepare_command("a | b", True, "bash", True)
    zsh, _ = process_mod.prepare_command("a | b", True, "/bin/zsh", True)
    sh, _ = process_mod.prepare_command("a | b", True, "sh", True)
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


async def _background_status(command: str, shell: str) -> str:
    started = await run_shell_command(command, shell=shell, background=True)
    handle = started.split("Handle:")[1].split(".")[0].strip()
    out = await get_shell_background_registry().collect(handle, wait=10)
    return next(line for line in out.splitlines() if line.startswith("Status:"))


@pytest.mark.skipif(os.name != "posix", reason="PID tracking is POSIX-only")
@pytest.mark.parametrize("shell", ["bash", "zsh"])
@pytest.mark.asyncio
async def test_a_background_command_reports_a_failed_pipe_stage(shell):
    if shutil.which(shell) is None:
        pytest.skip(f"needs {shell}")
    status = await _background_status("false | tail -1", shell)
    assert "exited (code 0; but a pipe stage failed: stage statuses 1 0" in status


@pytest.mark.skipif(os.name != "posix", reason="PID tracking is POSIX-only")
@pytest.mark.asyncio
async def test_a_clean_background_pipeline_reports_a_plain_code():
    assert await _background_status("echo hi | cat", "bash") == (
        "Status: exited (code 0)"
    )


@pytest.mark.skipif(os.name != "posix", reason="PID tracking is POSIX-only")
@pytest.mark.parametrize("shell", ["bash", "zsh"])
@pytest.mark.asyncio
async def test_stages_are_reported_inside_a_private_pid_namespace(monkeypatch, shell):
    """PID discovery is off there; the stage record needs none of it."""
    if shutil.which(shell) is None:
        pytest.skip(f"needs {shell}")
    monkeypatch.setattr(run_mod, "has_private_pid_namespace", lambda *a, **k: True)
    res = await run_shell_command("false | tail -1", shell=shell)
    assert "Exit Code: 0 (but a pipe stage failed: stage statuses 1 0" in res
    assert "Background PIDs: (none)" in res


def test_prepare_command_without_pid_tracking_wraps_only_for_stages():
    plain, no_file = process_mod.prepare_command("a | b", False, "bash")
    assert (plain, no_file) == ("a | b", None)
    wrapped, stage_file = process_mod.prepare_command("a | b", False, "bash", True)
    try:
        assert stage_file is not None
        assert "pgrep" not in wrapped and "echo $$" not in wrapped
        assert "${PIPESTATUS[*]}" in wrapped
    finally:
        process_mod.cleanup_temp_file(stage_file)
    # A shell that keeps no stage array has nothing to wrap for.
    assert process_mod.prepare_command("a | b", False, "sh", True) == ("a | b", None)


@pytest.fixture
def temp_dir_with_a_space(tmp_path, monkeypatch):
    """A TMPDIR such as `/tmp/zrb work`: the wrapper's file lives under it."""
    spaced = tmp_path / "zrb work's dir"
    spaced.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(spaced))
    return spaced


@pytest.mark.skipif(os.name != "posix", reason="PID tracking is POSIX-only")
@pytest.mark.parametrize("shell", ["bash", "zsh"])
@pytest.mark.asyncio
async def test_a_temp_dir_with_a_space_does_not_lose_the_stages(
    temp_dir_with_a_space, shell
):
    if shutil.which(shell) is None:
        pytest.skip(f"needs {shell}")
    res = await run_shell_command("false | tail -1", shell=shell)
    assert "Exit Code: 0 (but a pipe stage failed: stage statuses 1 0" in res
    status = await _background_status("false | tail -1", shell)
    assert "but a pipe stage failed: stage statuses 1 0" in status
