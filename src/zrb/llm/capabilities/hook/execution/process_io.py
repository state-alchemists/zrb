"""Pipe and thread plumbing for a command hook's subprocess."""

import os
import selectors
import subprocess
from collections.abc import Callable
from typing import IO, TypeVar, cast

from zrb.util.async_thread import run_in_daemon

T = TypeVar("T")

# One selector poll; one quiet interval after the child exits ends the read.
_HOOK_DRAIN_INTERVAL = 0.05

# Bounded so a large stdin payload cannot monopolize the loop between polls.
_PIPE_WRITE_CHUNK = 32768

# Per-stream cap on retained stdout/stderr bytes; excess bytes are drained and
# discarded to EOF so a noisy child cannot OOM or block on a full pipe.
_MAX_HOOK_OUTPUT_BYTES = 1024 * 1024


def read_hook_output(
    process: subprocess.Popen, stdin_payload: bytes
) -> tuple[bytes, bytes]:
    """Feed stdin and collect stdout/stderr, returning once the *child* exits,
    left unreaped for the caller to reap.

    ``Popen.communicate`` waits for pipe EOF, which never comes when a hook
    backgrounds work (``cmd & disown``) and a descendant keeps the pipes open.
    Output written by descendants after the child exits is dropped. Pipes are
    drained throughout so a hook writing more than a pipe buffer cannot block.

    The child is not reaped here: until it is, its pid, and so the hook's
    process group id, cannot be reused, which is what lets a timed-out hook's
    group be signalled again safely (`process_kill.reap_killed_process`).

    POSIX only; Windows cannot poll pipes, so it falls back to ``communicate``.
    """
    if os.name != "posix":
        return _capped(process.communicate(input=stdin_payload))

    sel = selectors.DefaultSelector()
    collected: dict[int, bytearray] = {}
    stdout_buf = bytearray()
    stderr_buf = bytearray()
    pending = memoryview(stdin_payload)
    try:
        _register_process_pipes(
            sel, process, stdout_buf, stderr_buf, collected, pending
        )
        _poll_until_child_exits(sel, process, collected, pending)
    finally:
        sel.close()
        for pipe in (process.stdin, process.stdout, process.stderr):
            _close_pipe(pipe)
    # The pipes can all close before the child exits.
    wait_for_exit(process)
    return bytes(stdout_buf), bytes(stderr_buf)


def has_exited(process: subprocess.Popen) -> bool:
    """Whether *process* has exited, without reaping it where the OS allows.

    A process with no pid to wait on (a stand-in) is asked through ``poll``.
    """
    pid = getattr(process, "pid", None)
    # Read off the module: typeshed declares `waitid` on Linux only, so a plain
    # attribute fails pyright on macOS even behind a `hasattr` guard.
    waitid = getattr(os, "waitid", None)
    if not isinstance(pid, int) or waitid is None:
        return process.poll() is not None
    try:
        state = waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
    except ChildProcessError:
        # Reaped already, by whoever owns it.
        return True
    return state is not None


def wait_for_exit(process: subprocess.Popen) -> None:
    """Block until *process* exits, leaving it unreaped where the OS allows."""
    pid = getattr(process, "pid", None)
    waitid = getattr(os, "waitid", None)
    if not isinstance(pid, int) or waitid is None:
        process.wait()
        return
    try:
        waitid(os.P_PID, pid, os.WEXITED | os.WNOWAIT)
    except ChildProcessError:
        # Reaped already, by whoever owns it.
        return


async def run_detached(
    func: Callable[[], T],
    name: str,
    on_orphan: Callable[[T], None] | None = None,
) -> T:
    """Await *func* on a daemon thread without holding interpreter shutdown.

    *on_orphan* receives the value *func* produced when the await was cancelled
    before that value landed: the caller is gone, so what the thread was making
    is nobody's to clean up — see ``run_in_daemon``.
    """
    return await run_in_daemon(func, name=name, on_orphan=on_orphan)


def _capped(streams: tuple[bytes | None, bytes | None]) -> tuple[bytes, bytes]:
    """Keep at most `_MAX_HOOK_OUTPUT_BYTES` of each collected stream."""
    stdout, stderr = streams
    return (stdout or b"")[:_MAX_HOOK_OUTPUT_BYTES], (stderr or b"")[
        :_MAX_HOOK_OUTPUT_BYTES
    ]


def _register_process_pipes(
    sel: selectors.BaseSelector,
    process: subprocess.Popen,
    stdout_buf: bytearray,
    stderr_buf: bytearray,
    collected: dict[int, bytearray],
    pending: memoryview,
) -> None:
    for pipe, buf in ((process.stdout, stdout_buf), (process.stderr, stderr_buf)):
        if pipe is not None:
            os.set_blocking(pipe.fileno(), False)
            sel.register(pipe, selectors.EVENT_READ)
            collected[pipe.fileno()] = buf
    if process.stdin is not None:
        if pending:
            os.set_blocking(process.stdin.fileno(), False)
            sel.register(process.stdin, selectors.EVENT_WRITE)
        else:
            _close_pipe(process.stdin)


def _poll_until_child_exits(
    sel: selectors.BaseSelector,
    process: subprocess.Popen,
    collected: dict[int, bytearray],
    pending: memoryview,
) -> None:
    while sel.get_map():
        # Sampled before the select: once the child is gone, everything it wrote
        # is already in the pipes, so a select that finds nothing means nothing
        # is left. Sampled after, a child that writes and exits between the two
        # would leave its output unread.
        exited = has_exited(process)
        events = sel.select(timeout=_HOOK_DRAIN_INTERVAL)
        for key, _ in events:
            if process.stdin is not None and key.fileobj is process.stdin:
                pending = _write_stdin(sel, process.stdin, pending)
            else:
                _read_pipe(sel, key, collected[key.fd])
        if not exited:
            continue
        if process.stdin is not None:
            _unregister(sel, process.stdin)
            _close_pipe(process.stdin)
        if not events:
            break


def _read_pipe(
    sel: "selectors.BaseSelector",
    key: "selectors.SelectorKey",
    buf: bytearray,
    max_bytes: int = _MAX_HOOK_OUTPUT_BYTES,
) -> None:
    """Drain one ready pipe up to *max_bytes* retained; discard excess until EOF."""
    try:
        data = os.read(key.fd, 32768)
    except BlockingIOError:
        return
    except OSError:
        data = b""
    if data:
        remaining = max_bytes - len(buf)
        if remaining > 0:
            buf.extend(data[:remaining])
        return
    _unregister(sel, key.fileobj)
    _close_pipe(key.fileobj)


def _write_stdin(
    sel: "selectors.BaseSelector", stdin: "IO[bytes]", pending: memoryview
) -> memoryview:
    """Write what fits of *pending*; close stdin once it is fully delivered."""
    try:
        written = os.write(stdin.fileno(), pending[:_PIPE_WRITE_CHUNK])
    except BlockingIOError:
        return pending
    except (OSError, ValueError):
        # Broken pipe (child gone or never read stdin) or an already-closed fd.
        _unregister(sel, stdin)
        _close_pipe(stdin)
        return memoryview(b"")
    pending = pending[written:]
    if not pending:
        _unregister(sel, stdin)
        _close_pipe(stdin)
    return pending


def _unregister(sel: "selectors.BaseSelector", fileobj: object) -> None:
    """Drop *fileobj* from the selector, tolerating an already-dropped one."""
    try:
        # The selector was given this object to watch; drop that one.
        sel.unregister(cast("IO[bytes]", fileobj))
    except (KeyError, ValueError):
        pass


def _close_pipe(pipe: object) -> None:
    """Close a pipe, swallowing any error so it cannot fail the hook run."""
    close = getattr(pipe, "close", None)
    if close is None:
        return
    try:
        close()
    except Exception:
        pass
