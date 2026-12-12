"""The command package keeps the names its callers already import."""

import zrb.cmd.command as command
from zrb.cmd.cmd_result import CmdResult
from zrb.cmd.command.policy import check_unrecommended_commands
from zrb.cmd.command.process import kill_pid, terminate_process, wait_for_exit_and_drain
from zrb.cmd.command.shell import create_yielding_argv, resolve_shell


def test_the_package_reexports_the_public_helpers():
    assert command.CmdResult is CmdResult
    assert command.check_unrecommended_commands is check_unrecommended_commands
    assert command.resolve_shell is resolve_shell
    assert command.create_yielding_argv is create_yielding_argv
    assert command.kill_pid is kill_pid
    assert command.terminate_process is terminate_process
    assert command.wait_for_exit_and_drain is wait_for_exit_and_drain


def test_the_package_lists_every_name_it_reexports():
    assert {
        "CmdResult",
        "check_unrecommended_commands",
        "kill_pid",
        "resolve_shell",
        "run_command",
        "terminate_process",
        "wait_for_exit_and_drain",
    }.issubset(command.__all__)
