"""Run a shell command, stream its output, and stop its process tree.

The package splits the job by path: `policy` says what zrb reports as
unrecommended, `shell` resolves which interpreter runs it, `process` owns
spawn, wait and termination, `stream` reads and captures the output, and `run`
holds the public `run_command`. The package re-exports every name callers
import from `zrb.cmd.command`.
"""

from zrb.cmd.cmd_result import CmdResult
from zrb.cmd.command.policy import check_unrecommended_commands
from zrb.cmd.command.process import (
    PIPE_DRAIN_GRACE_SECONDS,
    close_transport,
    kill_pid,
    terminate_pid,
    terminate_process,
    wait_for_exit,
    wait_for_exit_and_drain,
)
from zrb.cmd.command.run import run_command
from zrb.cmd.command.shell import (
    create_yielding_argv,
    get_shell_flag,
    resolve_shell,
    with_shell_prelude,
)

__all__ = [
    "CmdResult",
    "PIPE_DRAIN_GRACE_SECONDS",
    "check_unrecommended_commands",
    "close_transport",
    "create_yielding_argv",
    "get_shell_flag",
    "kill_pid",
    "resolve_shell",
    "run_command",
    "terminate_pid",
    "terminate_process",
    "wait_for_exit",
    "wait_for_exit_and_drain",
    "with_shell_prelude",
]
