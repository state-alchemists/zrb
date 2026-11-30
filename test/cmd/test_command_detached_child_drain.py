"""`run_command` ends when the command ends, not when its pipes close.

A command may leave a child running with the output pipes in hand — a server, a
watcher, a daemon — and that child outlives the shell by design. Waiting for
the pipes to reach EOF before reading the exit code turned that into a hang:
the run sat for the whole `execution_timeout` (an hour by default) and the
timeout path then killed the process group, including the very child the task
meant to leave running.

The child here is spawned from Python rather than from a shell, so the case is
covered on Windows too, where the suite also runs.
"""

import asyncio
import sys

import psutil
import pytest

from zrb.cmd.command import run_command

# The child is started before the parent prints, so it inherits both pipes while
# they are still open. It never writes and never closes them: only its ending
# would bring the readers to EOF, which is exactly what the run must not wait on.
_CHILD_SCRIPT = "import time; time.sleep(30)"
_HEADER = (
    "import subprocess, sys\n"
    "child = subprocess.Popen([sys.executable, '-c', {child!r}])\n"
    "print('started', flush=True)\n"
    "print('child', child.pid, flush=True)\n"
)


def _detaching_script(line_count: int = 0) -> str:
    """A command that prints, then exits, leaving a child holding both pipes."""
    lines = "".join(
        f"print('line-{index}', flush=True)\n" for index in range(line_count)
    )
    return _HEADER.format(child=_CHILD_SCRIPT) + lines


def _child_pid(printed: list[str]) -> int:
    line = next(line for line in printed if line.startswith("child "))
    return int(line.split()[1])


def _has_exited(pid: int) -> bool:
    try:
        return psutil.Process(pid).status() == psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return True


def _kill_if_alive(pid: int) -> None:
    try:
        psutil.Process(pid).kill()
    except psutil.NoSuchProcess:
        pass


@pytest.mark.asyncio
async def test_a_command_whose_child_holds_the_pipes_returns_at_once():
    """The run ends with the shell, and leaves the child it started running."""
    printed: list[str] = []
    timeout = 5.0
    started_at = asyncio.get_running_loop().time()

    result, return_code = await run_command(
        [sys.executable, "-c", _detaching_script()],
        print_method=lambda line, **kwargs: printed.append(line),
        timeout=timeout,
    )
    elapsed = asyncio.get_running_loop().time() - started_at
    child_pid = _child_pid(printed)
    try:
        assert elapsed < timeout / 2, "the run waited for the pipes, not the shell"
        assert return_code == 0
        assert "started" in result.output
        assert not _has_exited(child_pid), "the child the command left was killed"
    finally:
        _kill_if_alive(child_pid)


@pytest.mark.asyncio
async def test_the_output_a_finished_command_wrote_is_all_kept():
    """The child keeps the pipes open past the shell, and the lines the shell
    wrote before it exited are still complete: the grace period is there to
    finish draining, not to discard what was already written."""
    printed: list[str] = []
    line_count = 200

    result, _ = await run_command(
        [sys.executable, "-c", _detaching_script(line_count)],
        print_method=lambda line, **kwargs: printed.append(line),
        timeout=5,
    )
    child_pid = _child_pid(printed)
    try:
        assert result.output.splitlines()[-line_count:] == [
            f"line-{index}" for index in range(line_count)
        ]
    finally:
        _kill_if_alive(child_pid)
