"""Closing a resource the voice features are done with, best-effort.

Covers a microphone stream that would not start, a transcription stream given up
on, and the Pipecat pipelines zrb pushes a capture into and reads speech out of.
A failure has no one left to report to, and must not reach the listening or the
speaking around it.

Shared by both voice features, so neither imports the other.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import socket
import sys
from collections.abc import Callable
from typing import BinaryIO, TypeVar

logger = logging.getLogger(__name__)

_T = TypeVar("_T")


async def close_quietly(close: Callable[[], object], what: str) -> None:
    """Close *what* through *close*; a failure is logged, never raised.

    *close* may be sync (a `sounddevice` stream) or async (a transcription
    stream, a Pipecat worker's cancel). Cancellation still propagates.
    """
    try:
        result = close()
        if inspect.isawaitable(result):
            await result
    except Exception as exc:
        logger.warning(f"Closing {what} failed: {exc}")


async def cancel_and_wait(
    task: "asyncio.Task[_T]", what: str, timeout: float
) -> "set[asyncio.Task[_T]]":
    """Cancel *task* and wait, at most *timeout*, for it to unwind.

    Returns the tasks that finished. A task that swallows its cancellation
    cannot be forced, so one still going at the deadline is logged and left
    rather than holding up the teardown. Its exception is read off whenever it
    does end, so the loop does not report it as never retrieved.
    """
    task.add_done_callback(_read_exception_off)
    task.cancel()
    done, _ = await asyncio.wait({task}, timeout=timeout)
    if not done:
        logger.warning(f"{what} is still running after being cancelled")
    return done


def shut_down_socket(source: BinaryIO) -> None:
    """End a read blocked on *source*'s socket, from another thread. Closing
    the reader itself would wait for the read, which holds its lock; a source
    not backed by a socket is left alone — a file object that is already closed
    (an `HTTPResponse` at the end of its body: its `fileno` reaches for a file
    it dropped) as much as one that never had one.

    The socket is wrapped in place and detached, never closed, so the reader
    keeps its descriptor. It is not duplicated: on Windows the number is a
    socket handle, which `os.dup` rejects."""
    try:
        handle = source.fileno()
    except (OSError, ValueError, AttributeError):
        return
    try:
        sock = socket.socket(fileno=handle)
    except (OSError, ValueError):
        return
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
    finally:
        sock.detach()
    if sys.platform == "win32":
        _cancel_pending_io(handle)


def _cancel_pending_io(handle: int) -> None:
    """Abort a `recv` blocked on *handle*: unlike on POSIX, a shutdown does
    not wake it on Windows, and closing the handle here would leave the
    reader to close it again once the number may belong to another socket."""
    # lazy: platform-only — `ctypes.windll` exists only on Windows, and
    # loading ctypes costs import time the other platforms never use.
    import ctypes

    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    kernel32.CancelIoEx(ctypes.c_void_p(handle), None)


def _read_exception_off(task: "asyncio.Task[object]") -> None:
    """Take a finished task's exception, so the loop does not report it later."""
    if not task.cancelled():
        task.exception()
