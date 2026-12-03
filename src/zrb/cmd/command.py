import asyncio
import codecs
import os
import re
import shutil
import signal
import sys
from collections import deque
from collections.abc import Callable
from typing import Any, TextIO, TypeVar

import psutil

from zrb.cmd.cmd_result import CmdResult
from zrb.config.config import CFG
from zrb.config.helper import get_shell_name, get_windows_posix_shell

_T = TypeVar("_T")

PIPE_DRAIN_GRACE_SECONDS = 0.5
_EXIT_POLL_MAX_SECONDS = 0.05


def check_unrecommended_commands(cmd_script: str) -> dict[str, str]:
    """Violating commands/patterns found in *cmd_script*, mapped to why each
    is unrecommended (non-POSIX, platform-inconsistent, or unsafe)."""
    banned_commands = {
        "column": "Command isn't included in Ubuntu packages and is not POSIX compliant",
        "eval": "Avoid eval as it can accidentally execute arbitrary strings",
        "realpath": "Not available by default on OSX",
        "source": "Not POSIX compliant; use '.' instead",
        "which": "Command in not POSIX compliant, use command -v",
    }
    banned_substrings = {
        "<(": "Process substitution isn't POSIX compliant and causes trouble",
    }
    banned_commands_regex = {
        r"grep.* -y": "grep -y does not work on Alpine; use grep -i",
        r"grep.* -P": "grep -P is not valid on OSX",
        r'readlink.+-.*f.+["$]': "readlink -f behaves differently on OSX",
        r"sort.*-V": "sort -V is not supported everywhere",
        r"sort.*--sort-versions": "sort --sort-version is not supported everywhere",
        r"(?:^|[|;&]\s*)ls\s": "Avoid using ls; use shell globs or find instead",
        # Plain `echo` is portable; only these two forms differ across shells.
        r"(?<![\w-])echo\s+-[neE]": (
            "echo -n/-e is not portable (dash and zsh differ); use printf instead"
        ),
        r"(?<![\w-])echo\s[^|;&]*\\": (
            "dash and zsh interpret backslash escapes in echo, bash does not; "
            "use printf instead"
        ),
    }
    violations = {}
    for cmd, reason in banned_commands.items():
        if re.search(rf"(?<![\w-]){re.escape(cmd)}(?![\w-])", cmd_script):
            violations[cmd] = reason
    for frag, reason in banned_substrings.items():
        if frag in cmd_script:
            violations[frag] = reason
    for pattern, reason in banned_commands_regex.items():
        if re.search(pattern, cmd_script):
            violations[pattern] = reason
    return violations


def resolve_shell(shell: str = "") -> tuple[str, str]:
    """Resolve a shell name (empty means ``CFG.SHELL``) into ``(shell, flag)``.

    On Windows a bare ``bash``/``sh`` resolves to a real POSIX shell, since a
    PATH lookup finds ``System32\\bash.exe``, the WSL launcher. See
    ``get_windows_posix_shell``.
    """
    shell = shell or CFG.SHELL
    flag = get_shell_flag(shell)
    # Only a bare name needs resolving to a path.
    if shell.lower() in ("bash", "sh"):
        shell = get_windows_posix_shell() or shell
    return shell, flag


_SHELL_FLAGS = {
    "node": "-e",
    "ruby": "-e",
    "php": "-r",
    "pwsh": "-Command",
    "powershell": "-Command",
    "cmd": "/c",
}


def get_shell_flag(shell: str) -> str:
    """The "run this string" flag for *shell*, looked up by shell name so an
    absolute path such as `C:\\...\\pwsh.exe` still gets `-Command`; `-c`
    for anything unlisted."""
    return _SHELL_FLAGS.get(get_shell_name(shell), "-c")


# The redirect fails quietly where /proc does not exist (macOS); `exec` keeps
# the pid, so the process group the caller kills is still this one.
_YIELD_TO_PARENT = (
    '{ echo 1000 > /proc/self/oom_score_adj; } 2>/dev/null; exec nice -n 10 "$@"'
)


def create_yielding_argv(argv: list[str]) -> list[str]:
    """Wrap *argv* so it yields to zrb: the OOM killer takes it (and what it
    spawns) before zrb, and the scheduler runs zrb's TUI and speech first.

    An agent's test suite or build is the usual reason the machine runs out of
    memory, and the chat is the process worth keeping. Unchanged on Windows,
    or when ``sh``, ``nice`` or the command itself is not found, so a missing
    program still fails with its own "not found".
    """
    if os.name == "nt" or not all(shutil.which(p) for p in ("sh", "nice", argv[0])):
        return argv
    return ["sh", "-c", _YIELD_TO_PARENT, "sh", *argv]


def _process_tree_pids(pid: int) -> list[int]:
    """Snapshot a process and its descendants' PIDs (best effort)."""
    try:
        parent = psutil.Process(pid)
        return [pid] + [child.pid for child in parent.children(recursive=True)]
    except psutil.NoSuchProcess:
        return [pid]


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
    pids = _process_tree_pids(process.pid) if is_running else []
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


async def _cancel_and_wait(future: "asyncio.Future[_T]") -> None:
    if future.done():
        return
    future.cancel()
    await asyncio.wait([future])
    # A cancelled `gather` can finish holding its children's CancelledError as
    # an exception; retrieving it keeps asyncio from logging it as unhandled.
    if not future.cancelled():
        future.exception()


def close_transport(process: asyncio.subprocess.Process) -> None:
    """Close *process*'s pipes while the loop is alive.

    Left to GC, the transport's ``__del__`` can run after the loop is gone and
    raise "Event loop is closed". It does not kill a process that has exited.
    """
    transport = getattr(process, "_transport", None)
    if transport is not None:
        transport.close()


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
    actual_print_method = print_method if print_method is not None else print
    if max_display_line is None:
        max_display_line = max(max_output_line, max_error_line)
    cmd_process = await _spawn(cmd, cwd, env_map, is_interactive)
    if register_pid_method is not None:
        register_pid_method(cmd_process.pid)
    if cmd_process.stdout is None or cmd_process.stderr is None:
        raise RuntimeError(
            "the command started without the pipes its output is read from"
        )
    display_lines = deque(maxlen=max_display_line if max_display_line > 0 else None)
    states = {
        "stdout": _StreamState(max_output_line),
        "stderr": _StreamState(max_error_line),
    }
    streams_task = asyncio.create_task(
        _read_streams(
            cmd_process.stdout,
            cmd_process.stderr,
            states,
            actual_print_method,
            display_lines,
        )
    )
    try:
        async with asyncio.timeout(timeout if timeout and timeout > 0 else None):
            # Wait for the command itself, then drain: reading the pipes first
            # waits for every holder of them, so a background child held the
            # run open until the timeout killed the child the task left running.
            return_code = await wait_for_exit_and_drain(
                cmd_process, streams_task, reporter=actual_print_method
            )
        _report_capture_loss(states, actual_print_method)
        stdout = states["stdout"].get_captured()
        stderr = states["stderr"].get_captured()
        display = "\r\n".join(display_lines)
        return CmdResult(stdout, stderr, display=display), return_code
    except (KeyboardInterrupt, asyncio.CancelledError, asyncio.TimeoutError):
        await _terminate_on_cancel(cmd_process, is_interactive, actual_print_method)
        raise
    finally:
        await _release_process(cmd_process, [streams_task])


async def _spawn(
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
        stdin=_get_cmd_stdin(is_interactive),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        limit=CFG.CMD_BUFFER_LIMIT,
    )


async def _release_process(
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


async def _terminate_on_cancel(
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


def _get_cmd_stdin(is_interactive: bool) -> int | TextIO:
    if is_interactive and sys.stdin.isatty():
        return sys.stdin
    return asyncio.subprocess.DEVNULL


async def _read_streams(
    stdout_stream: asyncio.StreamReader,
    stderr_stream: asyncio.StreamReader,
    states: "dict[str, _StreamState]",
    print_method: Callable[..., None],
    display_queue: deque[Any],
) -> None:
    """Read stdout and stderr from one multiplexed loop into *states*.

    One loop keeps interleaved output close to write order. Raw `read()`
    shows `\r`-driven progress live and cannot raise on an over-limit chunk;
    a line with no `\r`/`\n` is force-flushed past `CFG.CMD_BUFFER_LIMIT`.
    On cancel, each partial last line is flushed.
    """
    streams = {"stdout": stdout_stream, "stderr": stderr_stream}
    pending = {
        name: asyncio.ensure_future(stream.read(65536))
        for name, stream in streams.items()
    }
    try:
        while pending:
            done, _ = await asyncio.wait(
                pending.values(), return_when=asyncio.FIRST_COMPLETED
            )
            for name in list(pending.keys()):
                if pending[name] not in done:
                    continue
                chunk = _resolve_chunk(pending.pop(name))
                if not chunk:
                    _finalize_stream(states[name], print_method, display_queue)
                    continue
                _feed_stream(states[name], chunk, print_method, display_queue)
                pending[name] = asyncio.ensure_future(streams[name].read(65536))
    finally:
        for name, future in pending.items():
            future.cancel()
            _finalize_stream(states[name], print_method, display_queue)


class _StreamState:
    """Decode/line-buffer state for one subprocess stream.

    `max_line` is how many trailing lines to retain; non-positive keeps all
    (`maxlen=None`, since `deque(maxlen=0)` discards every append).
    """

    def __init__(self, max_line: int) -> None:
        self.max_line = max_line
        self.decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self.buffer = ""
        self.captured: deque[str] = deque(maxlen=max_line if max_line > 0 else None)
        self.dropped = 0
        # The line still arriving, one piece per chunk. Held apart from
        # `captured` so that a line with no `\n` costs an append per chunk
        # instead of a copy of everything read so far, and joined only when
        # the line ends: a piece carries no separator of its own.
        self.line_pieces: list[str] = []
        self.line_length = 0
        # A line cut for length is reported once, however many chunks it took.
        self.line_cut = False
        self.truncated = 0

    def capture(self, text: str) -> None:
        """Keep *text* verbatim, split into lines on `\\n` only."""
        parts = text.split("\n")
        # Every piece but the last ends a line; the last one carries on.
        for part in parts[:-1]:
            self._keep(part)
            self.capture_line()
        if parts[-1]:
            self._keep(parts[-1])

    def _keep(self, piece: str) -> None:
        """Hold the piece up to the bound, counting what does not fit.

        `CFG.CMD_BUFFER_LIMIT` bounds the line printed live above; it bounds
        one kept line here too, so a child that never prints a newline cannot
        grow the result without end.
        """
        room = CFG.CMD_BUFFER_LIMIT - self.line_length
        kept = piece[:room] if room > 0 else ""
        if len(kept) < len(piece) and not self.line_cut:
            self.line_cut = True
            self.truncated += 1
        if kept:
            self.line_pieces.append(kept)
            self.line_length += len(kept)

    def capture_line(self) -> None:
        """Finish the line arriving, however many pieces it took."""
        if self.max_line > 0 and len(self.captured) == self.max_line:
            self.dropped += 1
        self.captured.append("".join(self.line_pieces))
        self.line_pieces.clear()
        self.line_length = 0
        self.line_cut = False

    def get_captured(self) -> str:
        """The captured text with trailing newlines removed, like `$(...)`."""
        return "\n".join(self.captured).rstrip("\n")


def _resolve_chunk(future: "asyncio.Future[bytes]") -> bytes:
    try:
        return future.result()
    except Exception:
        return b""


def _emit_line(
    line: str,
    print_method: Callable[..., None],
    display_queue: deque[Any],
) -> None:
    clean_part = line.rstrip()
    if not clean_part:
        return
    try:
        print_method(clean_part, end="\r\n")
    except Exception:
        print_method(clean_part)
    display_queue.append(clean_part)


def _feed_stream(
    state: _StreamState,
    chunk: bytes,
    print_method: Callable[..., None],
    display_queue: deque[Any],
) -> None:
    text = state.decoder.decode(chunk)
    state.capture(text)
    state.buffer += text
    while True:
        match = re.search(r"[\r\n]", state.buffer)
        if match is None:
            break
        _emit_line(state.buffer[: match.start()], print_method, display_queue)
        state.buffer = state.buffer[match.end() :]
    if len(state.buffer) > CFG.CMD_BUFFER_LIMIT:
        _emit_line(state.buffer, print_method, display_queue)
        state.buffer = ""


def _finalize_stream(
    state: _StreamState,
    print_method: Callable[..., None],
    display_queue: deque[Any],
) -> None:
    text = state.decoder.decode(b"", final=True)
    state.capture(text)
    if state.line_pieces:
        state.capture_line()
    state.buffer += text
    _emit_line(state.buffer, print_method, display_queue)


def _report_capture_loss(
    states: "dict[str, _StreamState]",
    print_method: Callable[..., None],
) -> None:
    """Say what the capture lost, once the run is over: a cut line, a dropped one.

    They are different facts, so they are different notices: a line cut for
    length is still in the result, shortened; a dropped line is gone.
    """
    for stream, keyword in (
        ("stdout", "max_output_line"),
        ("stderr", "max_error_line"),
    ):
        state = states[stream]
        if state.truncated > 0:
            print_method(
                f"[{CFG.ROOT_GROUP_NAME}] truncated {state.truncated} {stream} "
                f"line(s) longer than {CFG.CMD_BUFFER_LIMIT} characters, keeping "
                f"the first of each. Raise {CFG.ENV_PREFIX}_CMD_BUFFER_LIMIT to "
                "keep more."
            )
        if state.dropped > 0:
            print_method(
                f"[{CFG.ROOT_GROUP_NAME}] dropped {state.dropped} {stream} line(s), "
                f"keeping the last {state.max_line}. Pass {keyword}=0 to "
                "keep every line."
            )


def kill_pid(pid: int, print_method: Callable[..., None] | None = None):
    """Kill a process and its children given the parent process ID."""
    actual_print_method = print_method if print_method is not None else print
    try:
        parent = psutil.Process(pid)
        children = parent.children(recursive=True)
        for child in children:
            actual_print_method(f"Killing child process {child.pid}")
            child.kill()
        actual_print_method(f"Killing process {pid}")
        parent.kill()
    except psutil.NoSuchProcess:
        actual_print_method(f"Process with pid: {pid} already terminated")
