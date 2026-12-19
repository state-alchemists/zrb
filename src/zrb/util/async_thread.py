"""Run blocking callables without making interpreter shutdown wait for them."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable
from functools import partial
from typing import TypeVar, cast

_T = TypeVar("_T")


async def run_in_daemon(
    func: Callable[..., _T],
    *args: object,
    name: str = "zrb-daemon",
    on_orphan: Callable[[_T], None] | None = None,
) -> _T:
    """Run *func* on a daemon thread and await its result.

    Cancellation stops waiting but cannot stop code already running in the
    thread. *on_orphan* receives a completed value after cancellation, on the
    event loop when available or on the callable's thread after loop shutdown.
    """
    loop = asyncio.get_running_loop()
    result: asyncio.Future[_T] = loop.create_future()

    threading.Thread(
        target=_run_daemon_worker,
        args=(func, args, loop, result, on_orphan),
        name=name,
        daemon=True,
    ).start()
    try:
        # Shielding keeps cancellation from cancelling the thread's future.
        return await asyncio.shield(result)
    except asyncio.CancelledError:
        result.add_done_callback(
            partial(_release_orphan_from_future, on_orphan=on_orphan)
        )
        raise


def _run_daemon_worker(
    func: Callable[..., _T],
    args: tuple[object, ...],
    loop: asyncio.AbstractEventLoop,
    result: "asyncio.Future[_T]",
    on_orphan: Callable[[_T], None] | None,
) -> None:
    try:
        value = func(*args)
    except BaseException as error:
        try:
            loop.call_soon_threadsafe(
                _settle_future, result, result.set_exception, error
            )
        except RuntimeError:
            return
    else:
        try:
            loop.call_soon_threadsafe(_settle_future, result, result.set_result, value)
        except RuntimeError:
            _release_orphan(on_orphan, value)


def _settle_future(
    result: "asyncio.Future[_T]", setter: Callable[..., None], value: object
) -> None:
    if not result.done():
        setter(value)


def _release_orphan(on_orphan: Callable[[_T], None] | None, value: object) -> None:
    """Hand a value nobody is waiting for to *on_orphan*, when there is one."""
    if on_orphan is not None:
        on_orphan(cast("_T", value))


def _release_orphan_from_future(
    future: "asyncio.Future[_T]", on_orphan: Callable[[_T], None] | None
) -> None:
    """Release what *future* holds unless it was cancelled or failed."""
    if future.cancelled():
        return
    if future.exception() is not None:
        return
    _release_orphan(on_orphan, future.result())
