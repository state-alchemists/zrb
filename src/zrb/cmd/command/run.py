"""Run a command and stream its output as it arrives."""

import asyncio
from collections.abc import Callable

from zrb.cmd.cmd_result import CmdResult
from zrb.cmd.command.process import (
    release_process,
    spawn_process,
    terminate_on_cancel,
    wait_for_exit_and_drain,
)
from zrb.cmd.command.stream import CommandOutput


async def run_command(
    cmd: list[str],
    cwd: str | None = None,
    env_map: dict[str, str] | None = None,
    print_method: Callable[..., None] | None = None,
    register_pid_method: Callable[[int], None] | None = None,
    max_output_line: int = 1000,
    max_error_line: int = 1000,
    max_display_line: int | None = None,
    timeout: float = 3600,
    is_interactive: bool = False,
) -> tuple[CmdResult, int]:
    """Execute a command, streaming stdout/stderr live as it arrives.

    Output reads like running the command in a terminal (`\\r`-driven progress
    is shown live). `is_interactive` (off by default) skips the new session and
    shares the parent's stdin, which can race; use it only for commands that
    need user input.

    `max_output_line` / `max_error_line` cap how many *trailing* lines the
    result retains; a non-positive value keeps every line. Dropped lines are
    reported once the run ends.

    The run ends when the command does, not when its pipes close: a child the
    command leaves holding them (`server &`) outlives it by design, so the pipes
    get a short grace to drain and are then dropped. Whatever the child wrote
    past that grace is reported as not fully captured.
    """
    print_output = print_method if print_method is not None else print
    cmd_process = await spawn_process(cmd, cwd, env_map, is_interactive)
    if register_pid_method is not None:
        register_pid_method(cmd_process.pid)
    output = _create_output(
        cmd_process,
        print_output,
        max_output_line,
        max_error_line,
        max_display_line,
    )
    try:
        async with asyncio.timeout(timeout if timeout and timeout > 0 else None):
            # Wait for the command itself, then drain: reading the pipes first
            # waits for every holder of them, so a background child held the
            # run open until the timeout killed the child the task left running.
            return_code = await wait_for_exit_and_drain(
                cmd_process, output.reader, reporter=print_output
            )
        output.report_loss()
        return _to_result(output), return_code
    except (KeyboardInterrupt, asyncio.CancelledError, asyncio.TimeoutError):
        await terminate_on_cancel(cmd_process, is_interactive, print_output)
        raise
    finally:
        await release_process(cmd_process, [output.reader])


def _create_output(
    cmd_process: asyncio.subprocess.Process,
    print_output: Callable[..., None],
    max_output_line: int,
    max_error_line: int,
    max_display_line: int | None,
) -> CommandOutput:
    if cmd_process.stdout is None or cmd_process.stderr is None:
        raise RuntimeError(
            "the command started without the pipes its output is read from"
        )
    if max_display_line is None:
        max_display_line = max(max_output_line, max_error_line)
    return CommandOutput(
        cmd_process.stdout,
        cmd_process.stderr,
        print_output,
        max_output_line,
        max_error_line,
        max_display_line,
    )


def _to_result(output: CommandOutput) -> CmdResult:
    return CmdResult(
        output.get_stdout(), output.get_stderr(), display=output.get_display()
    )
