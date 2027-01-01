"""Spawning the shell, reading its output, and keeping it alive or stopping it."""

import asyncio
import functools
import os
import platform
import shlex
import tempfile
from collections.abc import Callable, Set
from typing import TypeVar

from zrb.cmd.command import close_transport, terminate_process, wait_for_exit_and_drain
from zrb.config.config import CFG
from zrb.config.helper import get_shell_name
from zrb.llm.capabilities.sandbox import get_effective_sandbox_policy
from zrb.llm.capabilities.sandbox.os_sandbox import (
    SandboxUnavailableError,
    format_sandbox_denied_message,
    has_private_pid_namespace,
)
from zrb.llm.capabilities.tool.shell import pipe_stream
from zrb.llm.capabilities.tool.shell.capture import StreamCapture
from zrb.llm.contracts.shared.shell_cut import get_run_shell_cut_signal

T = TypeVar("T")

# The array each shell keeps the last pipeline's per-stage statuses in.
_PIPE_STATUS_ARRAYS = {"bash": "PIPESTATUS", "zsh": "pipestatus"}
# Starts the line of the PID file that carries them; the PID reader skips any
# line that is not a bare number, so the two share the file.
_PIPE_STAGES_PREFIX = "pipe-stages:"
# A stage killed by SIGPIPE.
_SIGPIPE_STATUS = 141

MOVE_TIMEOUT = "timeout"
"""The command's own timeout ran out."""

MOVE_CUT = "cut"
"""The user's send-now key needed the turn back."""


async def start_process(argv: list[str], cwd: str) -> asyncio.subprocess.Process:
    """Start a (possibly sandbox-wrapped) command with piped output."""
    return await pipe_stream.start_piped_process(argv, cwd)


async def start_background_shell(
    command: str,
    cwd: str,
    description: str,
    shell: str,
    dangerously_skip_sandbox: bool,
) -> str:
    """Hand the command to the background registry and report its handle."""
    # lazy: zrb internal — keeps the background registry off the hot
    # path most Shell calls take (foreground, non-backgrounded).
    from zrb.llm.capabilities.tool.shell.background import get_shell_background_registry

    registry = get_shell_background_registry()
    try:
        handle = await registry.start(
            command, cwd, description, shell, dangerously_skip_sandbox
        )
    except SandboxUnavailableError as e:
        return format_sandbox_denied_message(e)
    started = (
        f"Started background process. Handle: {handle}. "
        "Call MonitorProcess with this handle to check status."
    )
    note = registry.get_sandbox_note(handle)
    return f"{note}\n{started}" if note else started


async def wait_for_exit_or_adopt(
    process: "asyncio.subprocess.Process",
    command: str,
    stdout_cap: StreamCapture,
    stderr_cap: StreamCapture,
    on_chunk: "Callable[[], None] | None",
    timeout: int,
    drain_notices: list[str],
    allow_adopt: bool = True,
    temp_pid_file: str | None = None,
) -> "tuple[str, str | None]":
    """Wait for the command; report what ended the wait and its handle.

    An empty first element means the command finished on its own. Otherwise it
    is `MOVE_TIMEOUT` or `MOVE_CUT`, and either may have moved the process to
    the background (returning its handle) or left it where it is — see
    `_can_adopt` for which, and why. `allow_adopt` false keeps the process in
    the foreground, so a timeout kills it instead.
    """
    drain = _start_drain(
        process, stdout_cap, stderr_cap, on_chunk, drain_notices.append
    )
    cut_wait = _start_cut_wait()
    started = asyncio.get_running_loop().time()
    deadline = started + timeout
    adopt = functools.partial(
        _adopt_process,
        process,
        command,
        stdout_cap,
        stderr_cap,
        temp_pid_file=temp_pid_file,
        started_at=started,
    )
    try:
        while True:
            done = await _wait_for_first(drain, cut_wait, deadline)
            if drain in done:
                drain.result()
                return "", None
            if not done:
                await _stop_task(drain)
                handle = await adopt() if _can_adopt(allow_adopt) else None
                if handle is None:
                    await _kill_process(process)
                return MOVE_TIMEOUT, handle
            if not _can_adopt(allow_adopt):
                # Nothing to step aside for, and killing it is not what the
                # user asked for: drop this cut and keep waiting. The deadline
                # still applies.
                await _stop_task(cut_wait)
                cut_wait = None
                continue
            await _stop_task(drain)
            return MOVE_CUT, await adopt()
    finally:
        await _stop_task(cut_wait)
        await _stop_task(drain)


def can_track_pids(shell_flag: str, private_pid_namespace: bool) -> bool:
    """Whether the wrapper may report background PIDs for this command.

    Discovery needs POSIX process groups plus pgrep/ps, and a PID namespace's
    pids are not host pids: reporting them would let the model signal an
    unrelated process.
    """
    return (
        platform.system() != "Windows"
        and shell_flag == "-c"
        and not private_pid_namespace
    )


def can_track_stages(shell_flag: str) -> bool:
    """Whether the wrapper may record the stages of the command's last pipeline.

    Unlike PID discovery this needs no process groups and reports no PID, so a
    private PID namespace does not rule it out; it needs only a POSIX shell run
    with `-c` and a file the wrapper can append to.
    """
    return platform.system() != "Windows" and shell_flag == "-c"


def prepare_command(
    command: str,
    use_pid_tracking: bool,
    shell: str = "",
    track_stages: bool = False,
) -> tuple[str, str | None]:
    """Wrap the command to capture background PIDs and pipe stages, as asked.

    Every wrapper token gets its own line: a `;`-spliced wrapper breaks a
    command ending in a heredoc, a comment, a `;` or a newline.

    With *track_stages* and a *shell* that keeps a per-stage status array (bash,
    zsh), the wrapper also records the stages of the command's last pipeline in
    the same file, on a line `collect_pipe_statuses` reads: a pipeline exits
    with its last stage's status, so `pytest | tail` reports 0 whatever pytest
    did. Only the last pipeline is recorded: a later command replaces the array.
    """
    status_array = _PIPE_STATUS_ARRAYS.get(get_shell_name(shell))
    if not track_stages:
        status_array = None
    # `{ }` is a syntax error, so an empty command is not wrapped.
    if (not use_pid_tracking and status_array is None) or not command.strip():
        return command, None

    fd, temp_file = tempfile.mkstemp(prefix="zrb_pids_")
    os.close(fd)
    # A TMPDIR with a space (or a quote) is a normal user environment.
    quoted_file = shlex.quote(temp_file)
    wrapper = _create_wrapper(command, quoted_file, use_pid_tracking, status_array)
    return wrapper, temp_file


def failed_pipe_stage_note(returncode: int | None, stages: "list[int] | None") -> str:
    """Words for an exit code of 0 that hides a failed pipe stage, else ``""``.

    A pipeline exits with its last stage's status, so an earlier stage's
    failure is invisible in the code itself. A stage killed by SIGPIPE is not
    one: `git log | head -5` ends that way on purpose.
    """
    if returncode != 0 or not stages:
        return ""
    if all(status in (0, _SIGPIPE_STATUS) for status in stages[:-1]):
        return ""
    return (
        f"but a pipe stage failed: stage statuses {' '.join(map(str, stages))}; "
        "a pipeline exits with its last stage's status"
    )


def collect_pipe_statuses(temp_pid_file: str | None) -> list[int]:
    """The per-stage statuses `prepare_command` recorded, or ``[]``.

    Read it before `collect_background_pids` removes the file.
    """
    if not temp_pid_file or not os.path.exists(temp_pid_file):
        return []
    try:
        with open(temp_pid_file, "r", encoding="utf-8") as f:
            for line in f:
                if line.startswith(_PIPE_STAGES_PREFIX):
                    stages = line[len(_PIPE_STAGES_PREFIX) :].split()
                    return [int(s) for s in stages if s.isdigit()]
    except (OSError, ValueError) as e:
        CFG.LOGGER.debug(f"Failed to read pipe statuses: {e}")
    return []


_HOLD_SCRIPT = (
    '"$@"\n'
    "__zrb_code=$?\n"
    "wait\n"
    '__zrb_proc="${__ZRB_HOLD_PROC:-/proc}"\n'
    "while :; do\n"
    "  __zrb_alive=0\n"
    '  for __zrb_p in "$__zrb_proc"/[0-9]*; do\n'
    "    __zrb_pid=${__zrb_p##*/}\n"
    '    case "$__zrb_pid" in\n'
    '      1|"$$") continue ;;\n'
    "    esac\n"
    '    [ -r "$__zrb_p/stat" ] || continue\n'
    '    read -r __zrb_stat 2>/dev/null < "$__zrb_p/stat" || continue\n'
    '    case "${__zrb_stat##*) }" in\n'
    "      Z*|X*) continue ;;\n"
    "    esac\n"
    "    __zrb_alive=1\n"
    "    break\n"
    "  done\n"
    '  [ "$__zrb_alive" = 0 ] && break\n'
    "  sleep 0.1 2>/dev/null || sleep 1\n"
    "done\n"
    "exit $__zrb_code"
)

_HOLD_ARGV = (
    "sh",
    "-c",
    _HOLD_SCRIPT,
    "sh",
)
"""Keeps the sandboxed PID namespace alive until all descendants have finished.

A PID namespace is destroyed when its init exits, so a command that backgrounds
a child (e.g. ``sleep 30 &``) or double-forks would otherwise be reparented to
bwrap's PID 1 and SIGKILLed the moment the command's shell returned (plain
``wait`` in the holder only waits on its own direct children, which have
already exited). Inside ``--unshare-pid --proc /proc``, ``/proc/[0-9]*`` lists
only processes in this namespace (PID 1 is bwrap's init, ``$$`` is this
holder), so polling ``/proc`` with POSIX built-ins (ignoring zombies/dead
states) holds the namespace open until every descendant exits while preserving
the command's original exit code.
"""


def create_sandboxed_shell_argv(
    shell: str, shell_flag: str, command: str, skip: bool, hold: bool = False
) -> tuple[list[str], str | None]:
    """Wrap the shell invocation per the sandbox policy; return ``(argv, note)``.

    With *hold*, a private PID namespace keeps the command alive after its
    shell would have returned, which is what a ``Shell(background=True)``
    daemon needs.

    Raises ``SandboxUnavailableError`` in fallback="deny" mode.
    """
    # lazy: tests patch zrb.llm.capabilities.sandbox.create_sandboxed_argv; hoisting bypasses the mock
    from zrb.llm.capabilities.sandbox import create_sandboxed_argv

    policy = get_effective_sandbox_policy()
    inner = [shell, shell_flag, command]
    if hold and has_private_pid_namespace(policy, skip=skip):
        inner = [*_HOLD_ARGV, *inner]
    return create_sandboxed_argv(inner, policy, skip=skip)


def collect_background_pids(
    temp_pid_file: str | None, process_pid: int, delete: bool = True
) -> list[int]:
    """Read background PIDs from the temp file and remove it.

    Excludes the first line (the shell's ``$$``), ``process_pid``, this
    process, and PID 1. Under the Linux sandbox the shell runs in its own PID
    namespace, where the wrapper's ``pgrep -g`` also lists bwrap's namespace
    init as PID 1; it is never a command's background child, and PID 1 on the
    host is init too.
    """
    bg_pids = []
    if temp_pid_file and os.path.exists(temp_pid_file):
        try:
            with open(temp_pid_file, "r", encoding="utf-8") as f:
                pids = [int(ln.strip()) for ln in f if ln.strip().isdigit()]
            shell_pid = pids[0] if pids else -1
            for pid in pids[1:]:
                if pid not in (1, process_pid, shell_pid, os.getpid()):
                    bg_pids.append(pid)
            if delete:
                os.remove(temp_pid_file)
        except Exception as e:
            CFG.LOGGER.debug(f"Failed to parse background PIDs: {e}")
    return bg_pids


def cleanup_temp_file(temp_pid_file: str | None):
    """Safely removes the temp file if it exists."""
    if temp_pid_file and os.path.exists(temp_pid_file):
        try:
            os.remove(temp_pid_file)
        except Exception as e:
            CFG.LOGGER.debug(f"Failed to remove temp PID file: {e}")


def close_transport_if_started(process: "asyncio.subprocess.Process | None") -> None:
    """Close *process*'s pipes. A timeout cancels the drain before it does, and
    left open they warn at GC once the loop is gone."""
    if process is not None:
        close_transport(process)


async def kill_if_still_running(process: "asyncio.subprocess.Process | None") -> None:
    """Terminate *process* if it's still running."""
    if process is not None and process.returncode is None:
        await _kill_process(process)


def mark_report_read(handle: str) -> None:
    """Tell the registry the timeout report has shown what it captured.

    A report that adopted its command is assembled after the new readers have
    started, so it can hold output written after `adopt` seeded the read
    position. Without this, that slice would be replayed by the first
    `MonitorProcess`.
    """
    # lazy: zrb internal — keeps the background registry off the hot path
    # most Shell calls take (foreground, non-adopted).
    from zrb.llm.capabilities.tool.shell.background import get_shell_background_registry

    get_shell_background_registry().mark_read(handle)


def _start_drain(
    process: "asyncio.subprocess.Process",
    stdout_cap: StreamCapture,
    stderr_cap: StreamCapture,
    on_chunk: "Callable[[], None] | None",
    report_notice: Callable[[str], None],
) -> "asyncio.Future[int]":
    """Start reading both pipes and waiting for the process to exit."""
    if process.stdout is None or process.stderr is None:
        raise RuntimeError(
            "the shell process started without the pipes its output is read from"
        )
    # No return_exceptions: a broken reader should abort immediately.
    readers = asyncio.gather(
        _read_stream(process.stdout, stdout_cap, "stdout", on_chunk),
        _read_stream(process.stderr, stderr_cap, "stderr", on_chunk),
    )
    return asyncio.ensure_future(
        wait_for_exit_and_drain(process, readers, reporter=report_notice)
    )


def _start_cut_wait() -> "asyncio.Future[None] | None":
    """Wait for a cut newer than this run has seen.

    The one that arrived before this command started belongs to a tool call
    that has already returned.
    """
    cut = get_run_shell_cut_signal()
    if cut is None:
        return None
    return asyncio.ensure_future(cut.wait_for_cut(cut.generation))


async def _wait_for_first(
    drain: "asyncio.Future[int]",
    cut_wait: "asyncio.Future[None] | None",
    deadline: float,
) -> "Set[asyncio.Future[int] | asyncio.Future[None]]":
    """The waiters that finished first; empty when the deadline came first."""
    remaining = deadline - asyncio.get_running_loop().time()
    waiters = {drain} if cut_wait is None else {drain, cut_wait}
    done, _ = await asyncio.wait(
        waiters, timeout=max(remaining, 0), return_when=asyncio.FIRST_COMPLETED
    )
    return done


def _can_adopt(allow_adopt: bool = True) -> bool:
    """Whether a command may be moved out of the foreground.

    Adoption turned off (``LLM_SHELL_TIMEOUT_BACKGROUND_SECONDS`` is 0) leaves
    nowhere to move it, and `allow_adopt` false says the caller wants the
    command kept in the foreground. Nothing about the command itself rules it
    out, and a private PID namespace does not either — the handle is the host
    process the parent spawned: a delay that
    outlives its timeout is moved like any other process, since killing it would
    hand back neither the wait nor the work and would let the next command run
    early anyway.
    """
    return allow_adopt and CFG.LLM_SHELL_TIMEOUT_BACKGROUND_SECONDS > 0


async def _adopt_process(
    process: "asyncio.subprocess.Process",
    command: str,
    stdout_cap: StreamCapture,
    stderr_cap: StreamCapture,
    temp_pid_file: str | None = None,
    started_at: float | None = None,
) -> str:
    """Keep a process the caller stopped waiting for, under a background handle.

    The pipes and the captures are the caller's and still open, so the output
    the process has already produced stays where the report left off.
    """
    # lazy: zrb internal — keeps the background registry off the hot
    # path most Shell calls take (foreground, non-adopted).
    from zrb.llm.capabilities.tool.shell.background import get_shell_background_registry

    return await get_shell_background_registry().adopt(
        process,
        command,
        stdout_cap,
        stderr_cap,
        pid_file=temp_pid_file,
        started_at=started_at,
    )


async def _kill_process(process: "asyncio.subprocess.Process") -> None:
    await terminate_process(
        process,
        CFG.LLM_SHELL_KILL_WAIT_TIMEOUT / 1000,
        print_method=CFG.LOGGER.warning,
    )


async def _stop_task(task: "asyncio.Future[T] | None") -> None:
    """Cancel *task* if it is still running, and never let its outcome escape.

    A drain that ends this way is expected: its own `finally` cancels the
    readers, which is exactly what handing the pipes to the registry needs.
    A None *task* is nothing to stop.
    """
    if task is None:
        return
    if not task.done():
        task.cancel()
    await asyncio.gather(task, return_exceptions=True)


async def _read_stream(
    stream: asyncio.StreamReader,
    capture: StreamCapture,
    name: str,
    on_chunk: "Callable[[], None] | None" = None,
) -> None:
    """Read a stream into *capture*, calling `on_chunk` after each piece."""

    def feed(text: str) -> None:
        capture.echo(text)
        capture.feed(text)
        if on_chunk is not None:
            on_chunk()

    await pipe_stream.read_stream(stream, name, feed, strip_ansi_codes=True)


def _create_wrapper(
    command: str,
    quoted_file: str,
    use_pid_tracking: bool,
    status_array: str | None,
) -> str:
    if status_array is None:
        in_group = ""
        report = ""
        after_group = "__code=$?\n"
    else:
        # Read inside the group: zsh resets its array when the group ends, and
        # one simple command reads `$?` and the array before either changes.
        in_group = f'__code=$? __stages="${{{status_array}[*]}}"\n'
        # A sandbox may not let the shell write here; the stages are then lost,
        # not reported as an error.
        report = (
            f'echo "{_PIPE_STAGES_PREFIX} $__stages" >> {quoted_file} 2>/dev/null\n'
        )
        after_group = ""
    # `|| echo $$`: under macOS Seatbelt a sandboxed shell cannot exec the
    # setuid /bin/ps, but the shell is the group leader there, so $$ is the
    # PGID. $$ is written first so it can be excluded even when a wrapper
    # makes process.pid != $$.
    pid_start = f"echo $$ > {quoted_file}\n" if use_pid_tracking else ""
    pid_report = (
        f"pgrep -g $(ps -o pgid= -p $$ 2>/dev/null || echo $$) "
        f">> {quoted_file} 2>/dev/null || :\n"
        if use_pid_tracking
        else ""
    )
    return (
        f"{pid_start}"
        f"{{\n{command}\n{in_group}}}\n"
        f"{after_group}"
        f"{report}"
        f"{pid_report}"
        f"exit $__code"
    )
