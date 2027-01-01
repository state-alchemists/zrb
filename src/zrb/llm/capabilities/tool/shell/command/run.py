"""The Shell tool: one command, its output, and where it may continue."""

import asyncio
import os
from typing import Annotated, NamedTuple

from pydantic import Field

from zrb.cmd.command import resolve_shell, with_shell_prelude
from zrb.config.config import CFG
from zrb.llm.capabilities.permission import Capability, tag
from zrb.llm.capabilities.sandbox import get_effective_sandbox_policy
from zrb.llm.capabilities.sandbox.os_sandbox import (
    SandboxUnavailableError,
    format_sandbox_denied_message,
    has_private_pid_namespace,
)
from zrb.llm.capabilities.tool.file.observation import record_named_temp_paths
from zrb.llm.capabilities.tool.purpose import Purpose, requires_purpose
from zrb.llm.capabilities.tool.shell.capture import StreamCapture
from zrb.llm.capabilities.tool.shell.command.output import (
    create_live_shell_output_pusher,
    create_stream_captures,
    finish_shell_output,
    format_output,
    get_live_shell_ui,
    present_result,
)
from zrb.llm.capabilities.tool.shell.command.process import (
    can_track_pids,
    can_track_stages,
    cleanup_temp_file,
    close_transport_if_started,
    collect_background_pids,
    collect_pipe_statuses,
    create_sandboxed_shell_argv,
    kill_if_still_running,
    prepare_command,
    start_background_shell,
    start_process,
    wait_for_exit_or_adopt,
)
from zrb.llm.contracts.shared.agent_state import get_current_ui
from zrb.llm.contracts.shared.ambient_state import (
    get_active_worktree,
    resolve_worktree_path,
)


@requires_purpose
async def run_shell_command(
    command: Annotated[str, Field(description="Non-interactive command.")],
    purpose: Purpose = "",
    cwd: Annotated[str, Field(description="Working directory.")] = "",
    timeout: Annotated[
        int,
        Field(
            description=(
                "SECONDS, not milliseconds. Outrunning it moves the command to "
                "the background (not killed), reported with a handle."
            )
        ),
    ] = 120,
    max_chars: Annotated[
        int, Field(description="-1 uses the configured output limit.")
    ] = -1,
    shell: Annotated[
        str,
        Field(
            description=(
                "bash/zsh/sh (POSIX), pwsh/cmd (Windows), node/ruby/php "
                "(runtime); empty is the user's default."
            )
        ),
    ] = "",
    dangerously_skip_sandbox: Annotated[
        bool,
        Field(description="True exits the OS sandbox and requires user approval."),
    ] = False,
    background: Annotated[
        bool,
        Field(
            description=(
                "True for long-running processes (server, watcher): returns a handle at once; "
                "check with MonitorProcess."
            )
        ),
    ] = False,
    description: Annotated[
        str, Field(description="Label for a background process; default the command.")
    ] = "",
) -> str:
    """
    Runs a non-interactive command in a shell and returns its output. Fill
    ``purpose`` with why you are running it.

    Use it to RUN things: builds, tests, linters, git, package managers,
    scripts. Use the file tools to look at or change files: Read (with
    ``start_line``/``end_line``), Grep/Glob/LS to search and list, Edit/Write
    to change, RM/MV to remove and move. ``cat``, ``find``, ``sed -i`` and
    redirects into files are the wrong tool: the file tools check paths and
    report errors a shell command skips. Filtering a command's own output is
    fine (``git log | grep fix``). Call Shell, not Bash; pass
    ``shell="bash"`` for bash.

    - Put commands that run in a known order in one call:
      ``git fetch && git rebase origin/main`` (PowerShell 5 has no ``&&``,
      use ``;``; for node/ruby/php write one small script). Put independent
      checks in one call or in parallel calls. Never chain a step that needs
      this one's output.
    - stdin is closed: pass ``-y``, ``--yes`` or ``CI=true`` for prompts.
    - Output is truncated (a success keeps its end, a failure its start and
      end); the full output is saved to a temp file whose path is reported.
      Prefer bounded commands: ``git diff --stat`` before ``git diff``,
      ``head``/``wc -l`` before a raw dump.
    - A pipeline exits with its last stage's status: ``pytest | tail``
      returns 0 even when pytest fails. The result lists every stage's status,
      but only for the command's last pipeline, so end the command with it.

    Long commands: a command that outruns ``timeout`` is not killed. It moves
    to the background and you get a handle. To wait for slow work, start it
    with ``background=True`` (or let it time out) and wait with
    ``MonitorProcess(handle, wait=N)``. Never ``sleep`` or loop in the shell
    to wait: it blocks you, and a sleep past the timeout only buys a handle.
    Under the Linux PID-namespace sandbox both still work, but a child a
    command leaves behind dies with the shell, and background PIDs are not
    reported: those pids are namespace pids, not host ones.
    """
    cwd = _resolve_shell_cwd(cwd)
    record_named_temp_paths(command)
    if background:
        return await start_background_shell(
            command, cwd, description, shell, dangerously_skip_sandbox
        )
    try:
        launch = await _prepare_foreground_launch(
            command, shell, dangerously_skip_sandbox
        )
    except SandboxUnavailableError as e:
        return (
            f"{format_sandbox_denied_message(e)} Use the in-process file tools "
            "instead, or ask the user to adjust the sandbox configuration."
        )
    return await _run_foreground_command(
        command=command,
        cwd=cwd,
        argv=launch.argv,
        sandbox_note=launch.sandbox_note,
        max_chars=CFG.LLM_MAX_OUTPUT_CHARS if max_chars < 0 else max_chars,
        timeout=timeout,
        allow_adopt=True,
        temp_pid_file=launch.temp_pid_file,
    )


class _ForegroundLaunch(NamedTuple):
    argv: list[str]
    sandbox_note: str | None
    temp_pid_file: str | None


class _ProcessRun(NamedTuple):
    moved: str
    handle: str | None
    drain_notice: str | None
    stdout_cap: StreamCapture
    stderr_cap: StreamCapture


def _resolve_shell_cwd(cwd: str) -> str:
    """The directory a command runs in: the active worktree when none is named.

    A worktree entered with `EnterWorktree` is where the turn's work happens, so
    a shell that started in the parent checkout would edit the files the
    worktree was opened to leave alone.
    """
    if cwd:
        return resolve_worktree_path(cwd)
    return get_active_worktree() or os.getcwd()


async def _prepare_foreground_launch(
    command: str, shell: str, dangerously_skip_sandbox: bool
) -> _ForegroundLaunch:
    """Build the foreground launch off-thread, cleaning up its temp file on cancel.

    ``asyncio.to_thread`` cannot stop a worker thread once started: if this
    coroutine is cancelled mid-launch, the thread may still finish and create
    ``temp_pid_file``. Shielding the worker future lets a done-callback remove
    any abandoned temp file (and retrieve any worker exception) once it returns.
    """
    launch_task = asyncio.ensure_future(
        asyncio.to_thread(
            _create_foreground_launch, command, shell, dangerously_skip_sandbox
        )
    )
    try:
        return await asyncio.shield(launch_task)
    except asyncio.CancelledError:
        launch_task.add_done_callback(_cleanup_abandoned_launch)
        raise


def _cleanup_abandoned_launch(
    task: "asyncio.Future[_ForegroundLaunch]",
) -> None:
    """Remove any temp PID file produced by a launch whose caller was cancelled."""
    if task.cancelled() or task.exception() is not None:
        return
    cleanup_temp_file(task.result().temp_pid_file)


def _create_foreground_launch(
    command: str, shell: str, dangerously_skip_sandbox: bool
) -> _ForegroundLaunch:
    """The sandboxed argv for *command*; raises `SandboxUnavailableError` on deny."""
    resolved_shell, shell_flag = resolve_shell(shell)
    private_pid_namespace = has_private_pid_namespace(
        get_effective_sandbox_policy(), skip=dangerously_skip_sandbox
    )
    wrapper_command, temp_pid_file = prepare_command(
        command,
        can_track_pids(shell_flag, private_pid_namespace),
        resolved_shell,
        can_track_stages(shell_flag),
    )
    try:
        argv, sandbox_note = create_sandboxed_shell_argv(
            resolved_shell,
            shell_flag,
            with_shell_prelude(resolved_shell, wrapper_command),
            dangerously_skip_sandbox,
        )
    except BaseException:
        cleanup_temp_file(temp_pid_file)
        raise
    return _ForegroundLaunch(argv, sandbox_note, temp_pid_file)


async def _run_foreground_command(
    *,
    command: str,
    cwd: str,
    argv: list[str],
    sandbox_note: str | None,
    max_chars: int,
    timeout: int,
    allow_adopt: bool,
    temp_pid_file: "str | None",
) -> str:
    process = None
    handle: "str | None" = None
    try:
        process = await start_process(argv, cwd)
        run = await _wait_for_process(
            process, command, max_chars, timeout, allow_adopt, temp_pid_file
        )
        handle = run.handle
        pipe_stages = collect_pipe_statuses(temp_pid_file)
        bg_pids = collect_background_pids(
            temp_pid_file, process.pid, delete=handle is None
        )
        result = format_output(
            command,
            cwd,
            run.stdout_cap,
            run.stderr_cap,
            process.returncode,
            bg_pids,
            run.moved,
            timeout,
            run.drain_notice,
            handle,
            pipe_stages=pipe_stages,
        )
        return present_result(result, sandbox_note, handle, timeout, run.moved)
    except asyncio.CancelledError:
        cleanup_temp_file(temp_pid_file)
        try:
            await kill_if_still_running(process)
        except BaseException:
            CFG.LOGGER.debug("Shell cleanup on cancel failed", exc_info=True)
        raise
    except Exception as e:
        cleanup_temp_file(temp_pid_file)
        await kill_if_still_running(process)
        return (
            f"Error executing command: {e}. "
            "[SYSTEM SUGGESTION]: Check the command syntax and that any "
            "referenced files or programs exist, then retry."
        )
    finally:
        if handle is None:
            close_transport_if_started(process)


async def _wait_for_process(
    process: asyncio.subprocess.Process,
    command: str,
    max_chars: int,
    timeout: int,
    allow_adopt: bool,
    temp_pid_file: "str | None",
) -> _ProcessRun:
    """Wait for *process* while its output is captured and shown live."""
    live_ui = get_live_shell_ui(get_current_ui())
    stdout_cap, stderr_cap = create_stream_captures(max_chars, live_ui is not None)
    output_key = f"shell-{id(stdout_cap)}"
    on_chunk = (
        create_live_shell_output_pusher(live_ui, output_key, stdout_cap, stderr_cap)
        if live_ui is not None
        else None
    )
    drain_notices: list[str] = []
    try:
        moved, handle = await wait_for_exit_or_adopt(
            process,
            command,
            stdout_cap,
            stderr_cap,
            on_chunk,
            timeout,
            drain_notices,
            allow_adopt=allow_adopt,
            temp_pid_file=temp_pid_file,
        )
    finally:
        if live_ui is not None:
            finish_shell_output(live_ui, output_key, stdout_cap, stderr_cap)
    drain_notice = drain_notices[0] if drain_notices else None
    return _ProcessRun(moved, handle, drain_notice, stdout_cap, stderr_cap)


run_shell_command.__name__ = "Shell"
tag(run_shell_command, Capability.EXECUTE)
