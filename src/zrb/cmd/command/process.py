"""Spawning a command, waiting for it, and stopping its process tree."""

import asyncio
import os
import signal
import sys
from collections.abc import Callable
from typing import TextIO, TypeVar

import psutil

from zrb.config.config import CFG

_T = TypeVar("_T")

PIPE_DRAIN_GRACE_SECONDS = 0.5
_EXIT_POLL_MAX_SECONDS = 0.05


async def spawn_process(
    cmd: list[str],
    cwd: str | None,
    env_map: dict[str, str] | None,
    is_interactive: bool,
) -> "asyncio.subprocess.Process":
    """Start the child with piped output and a terminal-shaped environment.

    NO_COLOR is not set: any non-empty value (even "0") disables color, so
    absence is the only way to inherit the user's choice.
    """
    # An explicit empty mapping is authoritative too: it means "this child gets
    # nothing from my environment", and only a `None` mapping asks to inherit.
    child_env = (os.environ if env_map is None else env_map).copy()
    child_env["TERM"] = "xterm-256color"  # A capable but standard terminal
    return await asyncio.create_subprocess_exec(
        *cmd,
        cwd=os.getcwd() if cwd is None else cwd,
        env=child_env,
        start_new_session=not is_interactive,
        stdin=_get_command_stdin(is_interactive),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        limit=CFG.CMD_BUFFER_LIMIT,
    )


async def release_process(
    cmd_process: "asyncio.subprocess.Process", helper_tasks: "list[asyncio.Task]"
) -> None:
    """Cancel the helper tasks and close the transport while the loop is alive.

    Left to GC, a dangling task or the transport's `__del__` can run after the
    loop is gone and raise "Event loop is closed".
    """
    for task in helper_tasks:
        task.cancel()
    await asyncio.gather(*helper_tasks, return_exceptions=True)
    close_transport(cmd_process)


async def terminate_process(
    process: asyncio.subprocess.Process,
    grace_seconds: float,
    print_method: Callable[..., None] | None = None,
) -> None:
    """Gracefully terminate an asyncio subprocess tree, then force-kill survivors.

    *process* must have been started with ``start_new_session=True``. On
    POSIX the process group is signalled too: it is the only handle left on a
    backgrounded child once *process* has exited. The tree is snapshotted
    before signalling for the same reason.
    """
    group = _get_session_group(process)
    is_running = process.returncode is None
    if not is_running and group is None:
        return
    pids = _get_process_tree_pids(process.pid) if is_running else []
    _signal_process_group(group, "SIGTERM")
    if is_running:
        terminate_pid(process.pid, print_method=print_method)
    await _wait_for_tree_exit(process, group, grace_seconds)
    for pid in pids:
        if psutil.pid_exists(pid):
            kill_pid(pid, print_method=print_method)
    _signal_process_group(group, "SIGKILL")
    # Reap the child while the loop is alive; otherwise the child watcher logs
    # "Loop <...> that handles pid N is closed" at asyncio.run teardown.
    if process.returncode is None:
        try:
            await asyncio.wait_for(wait_for_exit(process), timeout=grace_seconds)
        except asyncio.TimeoutError:
            pass


async def terminate_on_cancel(
    cmd_process: "asyncio.subprocess.Process",
    is_interactive: bool,
    print_method: Callable[..., None],
) -> None:
    """Best-effort termination of *cmd_process* on interrupt/cancel/timeout.

    Escalates to a kill after `CFG.CMD_CLEANUP_TIMEOUT` and swallows secondary
    errors so the original exception propagates. A backgrounded child ignores
    SIGINT, so the process group is killed once the shell is gone.
    """
    cleanup_seconds = CFG.CMD_CLEANUP_TIMEOUT / 1000
    group = None if is_interactive else _get_session_group(cmd_process)
    try:
        if group is not None:
            os.killpg(group, signal.SIGINT)
        else:
            # No POSIX process groups on Windows; psutil hard-kills the tree.
            terminate_pid(cmd_process.pid, print_method=print_method)
        await asyncio.wait_for(wait_for_exit(cmd_process), timeout=cleanup_seconds)
    except asyncio.TimeoutError:
        print_method(
            f"Process {cmd_process.pid} did not terminate gracefully, killing."
        )
        kill_pid(cmd_process.pid, print_method=print_method)
    except Exception:
        pass
    if _is_group_alive(group):
        _signal_process_group(group, "SIGTERM")
        await _wait_for_tree_exit(cmd_process, group, cleanup_seconds)
        _signal_process_group(group, "SIGKILL")
    if cmd_process.returncode is None:
        try:
            await asyncio.wait_for(wait_for_exit(cmd_process), timeout=cleanup_seconds)
        except TimeoutError:
            pass


async def wait_for_exit(process: asyncio.subprocess.Process) -> int:
    """Wait for *process* itself to exit and return its exit code.

    Unlike ``Process.wait()``, which also waits for its pipes to close, so a
    background child holding them (``server &``) stalls it.
    """
    interval = 0.001
    while (returncode := process.returncode) is None:
        await asyncio.sleep(interval)
        interval = min(interval * 2, _EXIT_POLL_MAX_SECONDS)
    return returncode


async def wait_for_exit_and_drain(
    process: asyncio.subprocess.Process,
    readers: "asyncio.Future[_T]",
    drain_grace: float = PIPE_DRAIN_GRACE_SECONDS,
    reporter: "Callable[[str], None] | None" = None,
) -> int:
    """Wait for *process* to exit, then up to *drain_grace* for *readers*.

    Returns the exit code. Readers still going after the grace are reading a
    background child's output: they are cancelled and the pipes closed, so
    that child gets EPIPE on its next write unless its output is redirected.
    A reader's failure is raised at once. If output is discarded after the
    grace, *reporter* receives a short notice.
    """
    exit_task = asyncio.ensure_future(wait_for_exit(process))
    try:
        done, _ = await asyncio.wait(
            [exit_task, readers], return_when=asyncio.FIRST_COMPLETED
        )
        if readers not in done:
            await asyncio.wait([readers], timeout=drain_grace)
        if readers.done():
            readers.result()
        else:
            if reporter is not None:
                reporter(
                    f"[{CFG.ROOT_GROUP_NAME}] output not fully captured: a "
                    "background child kept the pipe open past the drain grace."
                )
            await _cancel_and_wait(readers)
            close_transport(process)
        return await exit_task
    finally:
        await _cancel_and_wait(exit_task)
        await _cancel_and_wait(readers)


def close_transport(process: asyncio.subprocess.Process) -> None:
    """Close *process*'s pipes while the loop is alive.

    Left to GC, the transport's ``__del__`` can run after the loop is gone and
    raise "Event loop is closed". It does not kill a process that has exited.
    """
    transport = getattr(process, "_transport", None)
    if transport is not None:
        transport.close()


def terminate_pid(pid: int, print_method: Callable[..., None] | None = None) -> None:
    """Gracefully terminate a process and its children via ``psutil``.

    Pair with ``kill_pid`` to force-kill survivors after a grace period.
    """
    actual_print_method = print_method if print_method is not None else print
    try:
        parent = psutil.Process(pid)
        tree = parent.children(recursive=True) + [parent]
    except psutil.NoSuchProcess:
        return
    for proc in tree:
        try:
            proc.terminate()
        except psutil.NoSuchProcess:
            pass
        except Exception as e:
            actual_print_method(f"Failed to terminate process {proc.pid}: {e}")


def kill_pid(pid: int, print_method: Callable[..., None] | None = None):
    """Kill a process and its children given the parent process ID."""
    actual_print_method = print_method if print_method is not None else print
    try:
        parent = psutil.Process(pid)
    except psutil.NoSuchProcess:
        actual_print_method(f"Process with pid: {pid} already terminated")
        return
    try:
        children = parent.children(recursive=True)
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        children = []
    for child in children:
        actual_print_method(f"Killing child process {child.pid}")
        try:
            child.kill()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    actual_print_method(f"Killing process {pid}")
    try:
        parent.kill()
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        pass


def _get_command_stdin(is_interactive: bool) -> int | TextIO:
    if is_interactive and sys.stdin.isatty():
        return sys.stdin
    return asyncio.subprocess.DEVNULL


async def _cancel_and_wait(future: "asyncio.Future[_T]") -> None:
    if future.done():
        return
    future.cancel()
    await asyncio.wait([future])
    # A cancelled `gather` can finish holding its children's CancelledError as
    # an exception; retrieving it keeps asyncio from logging it as unhandled.
    if not future.cancelled():
        future.exception()


def _get_process_tree_pids(pid: int) -> list[int]:
    """Snapshot a process and its descendants' PIDs (best effort)."""
    try:
        parent = psutil.Process(pid)
        return [pid] + [child.pid for child in parent.children(recursive=True)]
    except psutil.NoSuchProcess:
        return [pid]


def _get_session_group(process: asyncio.subprocess.Process) -> int | None:
    """The group a ``start_new_session=True`` *process* leads, or None.

    Verified with the OS while *process* runs. Once it is reaped, POSIX never
    reuses a live group's id as a pid, so a process holding that pid means
    the group has ended. Never zrb's own group.
    """
    if not (hasattr(os, "killpg") and hasattr(os, "getpgid")):
        return None
    group = process.pid
    try:
        if group == os.getpgid(0):
            return None
        if process.returncode is None:
            if os.getpgid(group) != group:
                return None
        elif psutil.pid_exists(group):
            return None
    except OSError:
        return None
    return group


def _signal_process_group(group: int | None, sig_name: str) -> None:
    """Send ``signal.<sig_name>`` to *group*, if any. By name because
    ``signal.SIGKILL`` does not exist on Windows."""
    if group is None:
        return
    try:
        os.killpg(group, getattr(signal, sig_name))
    except OSError:
        pass


def _is_group_alive(group: int | None) -> bool:
    if group is None:
        return False
    try:
        os.killpg(group, 0)
    except OSError:
        return False
    return True


async def _wait_for_tree_exit(
    process: asyncio.subprocess.Process, group: int | None, timeout: float
) -> None:
    """Wait up to *timeout* for *process* and every member of *group* to exit."""
    deadline = asyncio.get_running_loop().time() + timeout
    while process.returncode is None or _is_group_alive(group):
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            return
        await asyncio.sleep(min(_EXIT_POLL_MAX_SECONDS, remaining))
