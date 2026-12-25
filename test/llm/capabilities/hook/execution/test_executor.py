import asyncio
import contextvars
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import cast

import pytest

from zrb.llm.capabilities.approval.any_approval_channel import AnyApprovalChannel
from zrb.llm.capabilities.hook.contracts.interface import HookContext, HookResult
from zrb.llm.capabilities.hook.contracts.types import HookEvent
from zrb.llm.capabilities.hook.execution.executor import (
    ThreadPoolHookExecutor,
    get_hook_executor,
    shutdown_hook_executor,
)
from zrb.llm.presentation.ui.any_ui import AnyUI


@pytest.mark.asyncio
async def test_executor_lifecycle():
    existing_worker_ids = {
        thread.ident
        for thread in threading.enumerate()
        if thread.name.startswith("zrb-hook-")
    }
    executor = ThreadPoolHookExecutor(max_workers=2)
    executor.start()
    worker_ids = {
        thread.ident
        for thread in threading.enumerate()
        if thread.name.startswith("zrb-hook-")
    } - existing_worker_ids

    async with executor.execution_context() as ctx:
        assert ctx == executor

    executor.shutdown()
    assert not any(
        thread.ident in worker_ids and thread.is_alive()
        for thread in threading.enumerate()
    )


@pytest.mark.parametrize("max_workers", [0, -1])
def test_executor_rejects_non_positive_max_workers(max_workers):
    with pytest.raises(ValueError, match="max_workers must be greater than 0"):
        ThreadPoolHookExecutor(max_workers=max_workers)


@pytest.mark.asyncio
async def test_executor_uses_at_most_max_workers_threads_for_a_burst():
    existing_hook_threads = {
        thread.ident
        for thread in threading.enumerate()
        if thread.name.startswith("zrb-hook-")
    }
    executor = ThreadPoolHookExecutor(max_workers=2, default_timeout=10)
    executor.start()
    release = threading.Event()
    started = threading.Event()
    active_hooks = 0
    active_lock = threading.Lock()

    async def blocked(ctx):
        nonlocal active_hooks
        with active_lock:
            active_hooks += 1
            if active_hooks == 2:
                started.set()
        release.wait(5)
        return HookResult(success=True)

    calls = [
        asyncio.create_task(executor.execute_hook(blocked, _start_context()))
        for _ in range(10)
    ]
    assert await asyncio.to_thread(started.wait, 5)
    await asyncio.sleep(0.05)
    hook_threads = {
        thread.ident
        for thread in threading.enumerate()
        if thread.name.startswith("zrb-hook-")
    }
    # Two hooks ran at once above, so the pool did its job; this counts the
    # threads it made. The check is a bound, not an equality: a worker the
    # sampler catches mid-start only makes the count smaller, while one beyond
    # the pool's width would still show here.
    assert len(hook_threads - existing_hook_threads) <= 2

    release.set()
    results = await asyncio.gather(*calls)
    executor.shutdown()
    assert all(result.success for result in results)


@pytest.mark.asyncio
async def test_executor_execute_hook():
    executor = ThreadPoolHookExecutor()
    executor.start()

    async def sample_hook(ctx):
        return HookResult(success=True, output="Done")

    ctx = HookContext(
        event=HookEvent.SESSION_START, event_data={}, hook_event_name="start"
    )
    result = await executor.execute_hook(sample_hook, ctx)

    assert result.success is True
    assert result.message == "Done"
    executor.shutdown()


def _start_context():
    return HookContext(
        event=HookEvent.SESSION_START, event_data={}, hook_event_name="start"
    )


def _hook_that_waits(started: threading.Event, stopped: threading.Event):
    async def hook(ctx):
        started.set()
        try:
            await asyncio.sleep(30)
        finally:
            stopped.set()
        return HookResult(success=True)

    return hook


def _expire_timeouts_once_started(
    monkeypatch: pytest.MonkeyPatch, started: threading.Event
) -> "asyncio.Future[None]":
    """Run the loop's clock past any timeout the moment the hook is running.

    A short real timeout races the pool thread: on a loaded runner it fires before
    the hook enters its `try`, cancels a hook that never ran, and a test asserting
    that the hook's `finally` ran fails for a reason that is not the code's. The
    test gives the call a timeout it cannot reach, and this jumps the loop's clock
    over it once `started` is set, so the timeout fires after the hook began and
    never on a wall-clock race. Await the returned future to see the watcher end.
    """
    loop = asyncio.get_running_loop()
    real_time = loop.time
    skew = 0.0
    monkeypatch.setattr(loop, "time", lambda: real_time() + skew)

    async def expire() -> None:
        nonlocal skew
        assert await asyncio.to_thread(started.wait, 30), "the hook never started"
        skew = 3600.0

    return asyncio.ensure_future(expire())


@pytest.mark.asyncio
async def test_a_timed_out_hook_is_cancelled_not_left_running(monkeypatch):
    executor = ThreadPoolHookExecutor(default_timeout=1)
    executor.start()
    started, stopped = threading.Event(), threading.Event()
    watcher = _expire_timeouts_once_started(monkeypatch, started)

    result = await executor.execute_hook(
        _hook_that_waits(started, stopped), _start_context(), timeout=600
    )
    await watcher

    assert result.success is False
    assert result.exit_code == 124
    assert stopped.is_set()
    executor.shutdown()


@pytest.mark.asyncio
async def test_cancelling_the_caller_cancels_the_hook():
    executor = ThreadPoolHookExecutor(default_timeout=60)
    executor.start()
    started, stopped = threading.Event(), threading.Event()
    call = asyncio.ensure_future(
        executor.execute_hook(_hook_that_waits(started, stopped), _start_context())
    )
    assert await asyncio.to_thread(started.wait, 5)

    call.cancel()

    with pytest.raises(asyncio.CancelledError):
        await call
    assert stopped.is_set()
    executor.shutdown()


@pytest.mark.asyncio
async def test_a_hook_cancellation_cannot_reach_holds_its_caller_only_briefly(
    monkeypatch,
):
    executor = ThreadPoolHookExecutor(default_timeout=60, cancel_grace_seconds=0.2)
    executor.start()
    release = threading.Event()
    hook_started = threading.Event()

    async def blocked(ctx):
        hook_started.set()
        release.wait(5)
        return HookResult(success=True)

    watcher = _expire_timeouts_once_started(monkeypatch, hook_started)
    started = time.monotonic()
    result = await executor.execute_hook(blocked, _start_context(), timeout=600)
    elapsed = time.monotonic() - started
    await watcher

    assert result.exit_code == 124
    assert elapsed < 2
    release.set()
    executor.shutdown()


@pytest.mark.asyncio
async def test_a_hook_cancelled_before_it_starts_never_runs():
    executor = ThreadPoolHookExecutor(max_workers=1, default_timeout=60)
    executor.start()
    release = threading.Event()
    ran = threading.Event()

    async def occupy(ctx):
        await asyncio.to_thread(release.wait, 5)
        return HookResult(success=True)

    async def queued(ctx):
        ran.set()
        return HookResult(success=True)

    busy = asyncio.ensure_future(executor.execute_hook(occupy, _start_context()))
    waiting = asyncio.ensure_future(executor.execute_hook(queued, _start_context()))
    await asyncio.sleep(0.1)

    waiting.cancel()
    # `cancel()` only schedules the cancellation: let it reach the pool before the
    # worker is freed, or a loaded machine lets the queued hook start first.
    with pytest.raises(asyncio.CancelledError):
        await waiting
    release.set()
    await busy

    executor.shutdown()
    assert not ran.is_set()


@pytest.mark.asyncio
async def test_a_hook_runs_in_the_callers_context():
    """A pool thread starts with an empty context: without the copy, a hook
    sees none of the caller's ambient state — the run's model, its tool call."""
    executor = ThreadPoolHookExecutor()
    executor.start()
    ambient: contextvars.ContextVar[str] = contextvars.ContextVar("ambient")
    seen: list[str | None] = []

    async def reads_the_caller_context(ctx):
        seen.append(ambient.get("unset"))
        return HookResult(success=True)

    token = ambient.set("the run's model")
    try:
        result = await executor.execute_hook(reads_the_caller_context, _start_context())
    finally:
        ambient.reset(token)
        executor.shutdown()

    assert result.success is True
    assert seen == ["the run's model"]


@pytest.mark.asyncio
async def test_a_hook_does_not_inherit_what_is_bound_to_the_callers_loop():
    "The hook runs in an event loop of its own, so the chat's UI, tool"
    from zrb.llm.capabilities.approval.approval_channel import current_approval_channel
    from zrb.llm.contracts.shared.agent_state import current_model, current_ui

    executor = ThreadPoolHookExecutor()
    executor.start()
    seen: dict = {}

    async def reads_the_caller_context(ctx):
        seen.update(
            ui=current_ui.get(),
            channel=current_approval_channel.get(),
            model=current_model.get(),
        )
        return HookResult(success=True)

    ui = cast(AnyUI, object())
    channel = cast(AnyApprovalChannel, object())
    tokens = [
        (current_ui, current_ui.set(ui)),
        (current_approval_channel, current_approval_channel.set(channel)),
        (current_model, current_model.set("the run's model")),
    ]
    try:
        await executor.execute_hook(reads_the_caller_context, _start_context())
        callers_ui = current_ui.get()
    finally:
        for var, token in reversed(tokens):
            var.reset(token)
        executor.shutdown()

    assert seen == {"ui": None, "channel": None, "model": "the run's model"}

    assert callers_ui is ui


def test_executor_singleton():
    executor = get_hook_executor()
    assert executor is not None
    shutdown_hook_executor()


def test_a_cancelled_hook_cannot_hold_interpreter_exit():
    script = """
import asyncio
import threading

from zrb.llm.capabilities.hook.execution.executor import ThreadPoolHookExecutor
from zrb.llm.capabilities.hook.contracts.interface import HookResult

started = threading.Event()
release = threading.Event()

async def slow_hook(context):
    started.set()
    release.wait()
    return HookResult(success=True)

async def main():
    executor = ThreadPoolHookExecutor(cancel_grace_seconds=0)
    task = asyncio.create_task(executor.execute_hook(slow_hook, None))
    while not started.is_set():
        await asyncio.sleep(0.01)
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass

asyncio.run(main())
"""
    env = os.environ | {"PYTHONPATH": str(Path(__file__).parents[5] / "src")}
    # What this checks is "does not hang forever", not speed: a generous
    # budget tolerates a slow/contended CI runner without weakening the check.
    subprocess.run(
        [sys.executable, "-c", script],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
        env=env,
    )


@pytest.mark.asyncio
async def test_run_inline_runs_here_and_shows_the_hook_no_turn_state():
    """An agent hook's model belongs to the caller's loop, so the hook runs on
    it — with the turn's UI and approval channel cleared, as a pool thread's
    copy clears them."""
    from zrb.llm.capabilities.approval.approval_channel import current_approval_channel
    from zrb.llm.contracts.shared.agent_state import (
        current_tool_confirmation,
        current_ui,
    )

    executor = ThreadPoolHookExecutor()
    seen: dict = {}

    async def hook(ctx):
        seen.update(
            thread=threading.current_thread(),
            loop=asyncio.get_running_loop(),
            ui=current_ui.get(),
            confirmation=current_tool_confirmation.get(),
            channel=current_approval_channel.get(),
        )
        return HookResult(success=True)

    tokens = [
        (current_ui, current_ui.set(cast(AnyUI, object()))),
        (
            current_approval_channel,
            current_approval_channel.set(cast(AnyApprovalChannel, object())),
        ),
    ]
    try:
        result = await executor.run_inline(hook, _start_context())
    finally:
        for var, token in reversed(tokens):
            var.reset(token)

    assert result.success is True
    assert seen["thread"] is threading.current_thread()
    assert seen["loop"] is asyncio.get_running_loop()
    assert seen["ui"] is None
    assert seen["confirmation"] is None
    assert seen["channel"] is None


@pytest.mark.asyncio
async def test_run_inline_bounds_the_hook_with_the_pools_timeout():
    executor = ThreadPoolHookExecutor(default_timeout=60)

    async def slow(ctx):
        await asyncio.sleep(30)
        return HookResult(success=True)

    started = time.monotonic()
    result = await executor.run_inline(slow, _start_context(), timeout=0.2)

    assert result.exit_code == 124
    assert time.monotonic() - started < 5
