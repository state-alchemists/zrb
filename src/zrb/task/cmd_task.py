"""A task that runs a shell command, locally or over SSH.

`CmdTask` owns where the command runs — the working directory, the shell and its
flag, and the remote host reached over `ssh` — how its output reaches the
console, and the `CmdTaskError` a non-zero return code raises. Resolving a
command that is still a template is `Cmd`'s job in `zrb.cmd`; spawning belongs
to `zrb.cmd.command`."""

import os
import re
from collections.abc import Callable
from functools import partial
from typing import Unpack

from zrb.attr.type import IntAttr, StrAttr
from zrb.cmd.any_cmd_val import AnyCmdVal
from zrb.cmd.cmd_result import CmdResult
from zrb.cmd.cmd_val import CmdVal, SingleCmdVal
from zrb.cmd.command import check_unrecommended_commands, get_shell_flag, run_command
from zrb.cmd.remote import get_remote_cmd_script
from zrb.config.config import CFG
from zrb.config.helper import get_shell_name
from zrb.context.any_context import AnyContext
from zrb.task.base.base_task import BaseTask
from zrb.task.base.params import BaseTaskParams
from zrb.util.attr import get_int_attr, get_str_attr
from zrb.util.secret import redact_env_map
from zrb.xcom.xcom import Xcom


class CmdTaskError(RuntimeError):
    """A shell command exited non-zero; `return_code` becomes zrb's exit code."""

    def __init__(self, task_name: str, return_code: int) -> None:
        # POSIX reports a signal-killed child as a negative return code. zrb's
        # exit code follows the shell convention, 128 + the signal number.
        if return_code < 0:
            return_code = 128 - return_code
        super().__init__(f"Process {task_name} exited ({return_code})")
        self.return_code = return_code


# A `{ctx.` in a plain string reaches the shell literally and may exit 0; the
# static guard covers docs and examples, while `_reject_unrendered_placeholder`
# handles user-defined commands.
_PLACEHOLDER = re.compile(r"\{ctx\.")


class CmdTask(BaseTask):
    def __init__(
        self,
        name: str,
        *,
        shell: StrAttr | None = None,
        shell_flag: StrAttr | None = None,
        remote_host: StrAttr | None = None,
        remote_port: IntAttr | None = None,
        remote_user: StrAttr | None = None,
        remote_password: StrAttr | None = None,
        remote_ssh_key: StrAttr | None = None,
        cmd: CmdVal = "",
        cwd: StrAttr | None = None,
        plain_print: bool = False,
        warn_unrecommended_command: bool | None = None,
        max_output_line: int = 1000,
        max_error_line: int = 1000,
        execution_timeout: int = 3600,
        is_interactive: bool = False,
        **kwargs: Unpack[BaseTaskParams],
    ):
        """Define a task that runs a shell command, locally or over SSH.

        Args:
            cmd: The command to run. A string, a `Tpl`, a callable taking the
                context, a `Cmd`/`CmdPath`, or a list of any of these joined as
                separate lines. A plain string is a literal and is never
                rendered, so a `{ctx.` placeholder in one reaches the shell as
                written; that raises `ValueError` — wrap the command in `Tpl`
                to have it rendered against the context.
            cwd: Working directory for the command; a `Tpl` or callable is
                resolved against the context. Defaults to the process's
                current working directory, i.e. where `zrb` was invoked.
            shell: Shell binary to run under. Defaults to `CFG.SHELL`.
            shell_flag: Flag making the shell read the command, such as `-c`.
                Inferred from `shell` when omitted.
            remote_host: Host to run on over SSH. When omitted the command runs
                locally, and every other `remote_*` value is ignored.
            remote_port: SSH port.
            remote_user: SSH user.
            remote_password: SSH password. Prefer `remote_ssh_key`.
            remote_ssh_key: Path to the private key used for SSH.
            plain_print: When True, stream output verbatim instead of prefixing
                each line with the task name and icon.
            warn_unrecommended_command: Whether to warn about patterns that are
                risky in a non-interactive shell. Defaults to the config setting.
            max_output_line: Trailing stdout lines to retain in the result;
                non-positive keeps every line. Dropped lines are reported.
            max_error_line: Same as `max_output_line`, for stderr.
            execution_timeout: Seconds before the command is killed.
            is_interactive: When True, attach the command to the terminal so it can
                prompt. Requires a TTY.

        Every other parameter is `BaseTask`'s.
        """
        super().__init__(
            name=name,
            **kwargs,
        )
        self._shell = shell
        self._shell_flag = shell_flag
        self._remote_host = remote_host
        self._remote_port = remote_port
        self._remote_user = remote_user
        self._remote_password = remote_password
        self._remote_ssh_key = remote_ssh_key
        self._cmd = cmd
        self._cwd = cwd
        self._max_output_line = max_output_line
        self._max_error_line = max_error_line
        self._execution_timeout = execution_timeout
        self._should_plain_print = plain_print
        self._warn_unrecommended_command = warn_unrecommended_command
        self._is_interactive = is_interactive
        _reject_unrendered_placeholder(name, cmd)

    async def _exec_action(self, ctx: AnyContext) -> CmdResult:
        """Run the command as a subprocess and return its captured output."""
        cmd_script = self._get_cmd_script(ctx)
        shell = self._get_shell(ctx)
        cwd = self._get_cwd(ctx)
        env_map = self._get_env_map(ctx)
        self._log_run_setup(ctx, cmd_script, shell, cwd, env_map)
        if self._is_unrecommended_command_warning_enabled():
            self._warn_unrecommended_commands(ctx, shell, cmd_script)
        ctx.log_info("Running script")
        cmd_result, return_code = await run_command(
            cmd=[shell, self._get_shell_flag(ctx), cmd_script],
            cwd=cwd,
            env_map=env_map,
            print_method=self._get_print_method(ctx),
            register_pid_method=self._create_pid_registrar(ctx),
            max_output_line=self._max_output_line,
            max_error_line=self._max_error_line,
            timeout=self._execution_timeout,
            is_interactive=self._is_interactive,
        )
        if return_code != 0:
            raise CmdTaskError(self._name, return_code)
        ctx.log_info(f"Exit status: {return_code}")
        return cmd_result

    def _log_run_setup(
        self,
        ctx: AnyContext,
        cmd_script: str,
        shell: str,
        cwd: str,
        env_map: dict[str, str],
    ) -> None:
        ctx.log_debug(f"Script: {self._format_script_for_log(cmd_script)}")
        ctx.log_debug(f"Shell: {shell}")
        ctx.log_debug(f"Working directory: {cwd}")
        # DEBUG output ends up in bug reports, so mask credential values.
        ctx.log_debug(
            f"Environment map: {redact_env_map(env_map, CFG.SECRET_ENV_PATTERNS)}"
        )

    def _get_print_method(self, ctx: AnyContext):
        if self._should_plain_print:
            return partial(ctx.print, plain=True)
        return ctx.print

    def _create_pid_registrar(self, ctx: AnyContext) -> Callable[[int], None]:
        xcom_pid_key = f"{self.name}-pid"
        if xcom_pid_key not in ctx.xcom:
            ctx.xcom[xcom_pid_key] = Xcom([])
        return lambda pid: ctx.xcom[xcom_pid_key].push(pid)

    def _is_unrecommended_command_warning_enabled(self) -> bool:
        if self._warn_unrecommended_command is None:
            return CFG.SHOW_UNRECOMMENDED_COMMAND_WARNING_ENABLED
        return self._warn_unrecommended_command

    def _warn_unrecommended_commands(
        self, ctx: AnyContext, shell: str, cmd_script: str
    ):
        # By name, not suffix: on Windows `shell` is an absolute `bash.exe` path.
        if get_shell_name(shell) in ("bash", "zsh"):
            unrecommended_commands = check_unrecommended_commands(cmd_script)
            if unrecommended_commands:
                ctx.log_warning("The script contains unrecommended commands")
            for command, reason in unrecommended_commands.items():
                ctx.log_warning(f"- {command}: {reason}")

    def _get_env_map(self, ctx: AnyContext) -> dict[str, str]:
        envs = {key: val for key, val in ctx.env.items()}
        # SSHPASS only for remote execution, so local commands never see it.
        remote_password = self._get_remote_execution_password(ctx)
        if self._remote_host is not None and remote_password != "":
            envs["SSHPASS"] = remote_password
        envs["PYTHONUNBUFFERED"] = "1"
        return envs

    def _get_remote_execution_password(self, ctx: AnyContext) -> str:
        """The password to export as ``SSHPASS`` for this command, if any.

        A subclass whose generated command can stay local even with
        ``remote_host`` set overrides this to return ``""`` when the command
        will not actually run over SSH.
        """
        return self._get_remote_password(ctx)

    def _get_shell(self, ctx: AnyContext) -> str:
        return get_str_attr(ctx, self._shell, CFG.SHELL)

    def _get_shell_flag(self, ctx: AnyContext) -> str:
        return get_str_attr(ctx, self._shell_flag, get_shell_flag(self._get_shell(ctx)))

    def _get_remote_host(self, ctx: AnyContext) -> str:
        return get_str_attr(ctx, self._remote_host, "")

    def _get_remote_port(self, ctx: AnyContext) -> int:
        return get_int_attr(ctx, self._remote_port, 22)

    def _get_remote_user(self, ctx: AnyContext) -> str:
        return get_str_attr(ctx, self._remote_user, "")

    def _get_remote_password(self, ctx: AnyContext) -> str:
        return get_str_attr(ctx, self._remote_password, "")

    def _get_remote_ssh_key(self, ctx: AnyContext) -> str:
        return get_str_attr(ctx, self._remote_ssh_key, "")

    def _get_cwd(self, ctx: AnyContext) -> str:
        return os.path.abspath(get_str_attr(ctx, self._cwd, os.getcwd()))

    def _get_cmd_script(self, ctx: AnyContext) -> str:
        if self._remote_host is None:
            return self._get_local_cmd_script(ctx)
        return self._get_remote_cmd_script(ctx)

    def _get_remote_cmd_script(self, ctx: AnyContext) -> str:
        return get_remote_cmd_script(
            cmd_script=self._get_local_cmd_script(ctx),
            host=self._get_remote_host(ctx),
            port=self._get_remote_port(ctx),
            user=self._get_remote_user(ctx),
            use_password=self._get_remote_password(ctx) != "",
            ssh_key=self._get_remote_ssh_key(ctx),
        )

    def _get_local_cmd_script(self, ctx: AnyContext) -> str:
        return self._resolve_cmd_val(ctx, self._cmd)

    def _resolve_cmd_val(self, ctx: AnyContext, cmd_val: CmdVal) -> str:
        if isinstance(cmd_val, list):
            resolved_lines = [
                self._resolve_single_cmd_val(ctx, single_cmd_val)
                for single_cmd_val in cmd_val
            ]
            return "\n".join(line for line in resolved_lines if line is not None)
        return self._resolve_single_cmd_val(ctx, cmd_val) or ""

    def _resolve_single_cmd_val(
        self, ctx: AnyContext, single_cmd_val: SingleCmdVal
    ) -> str | None:
        if isinstance(single_cmd_val, AnyCmdVal):
            return single_cmd_val.to_str(ctx)
        if callable(single_cmd_val):
            return single_cmd_val(ctx)
        if isinstance(single_cmd_val, str):
            return single_cmd_val
        return None

    def _format_script_for_log(self, script: str) -> str:
        lines = script.split("\n")
        if len(lines) == 1:
            return lines[0]
        numbered_lines = [
            f"   {str(number).rjust(4, '0')} | {line}"
            for number, line in enumerate(lines, start=1)
        ]
        return "\n" + "\n".join(numbered_lines)


def _reject_unrendered_placeholder(task_name: str, cmd: CmdVal) -> None:
    """Fail when a plain-string command carries a `{ctx.` placeholder.

    `Tpl`, `Cmd`/`CmdPath` and callables resolve against context; plain strings
    also allow shell braces such as `${VAR}` and `awk '{print}'`. The error
    names `cmd` or `cmd[<index>]` without quoting possible credentials.
    """
    values = cmd if isinstance(cmd, list) else [cmd]
    for index, value in enumerate(values):
        if isinstance(value, str) and _PLACEHOLDER.search(value):
            where = f"cmd[{index}]" if isinstance(cmd, list) else "cmd"
            raise ValueError(
                f"CmdTask({task_name!r}) has a `{{ctx.` placeholder in the plain "
                f"string `{where}`. A bare string is a literal and is never "
                "rendered, so the shell would receive those characters as "
                "written. Wrap it in `Tpl(...)` to render it against the task "
                "context."
            )
