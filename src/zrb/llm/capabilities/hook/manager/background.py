"""The fire-and-forget half of `HookManager`: spawn, bound, drain, stop."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from zrb.llm.capabilities.hook.contracts.interface import HookCallable, HookContext
from zrb.llm.capabilities.hook.contracts.types import HookType
from zrb.llm.capabilities.hook.execution.hook_deadline import hook_deadline
from zrb.llm.capabilities.hook.registry import HookRegistry

if TYPE_CHECKING:
    from collections.abc import Callable

logger = logging.getLogger(__name__)

# Bound fire-and-forget hooks: an unbounded pile of subprocesses from a
# high-frequency event exhausts file descriptors and, behind a serialized
# external tool, causes a timeout storm. The semaphore caps concurrency; the
# pending ceiling drops new hooks once the backlog is full.
_MAX_CONCURRENT_BG_HOOKS = 4
_MAX_PENDING_BG_HOOKS = 64


class HookManagerBackground:
    """Spawns async hooks without awaiting them, and settles them on shutdown.

    An async command or agent hook must not hold the agent: awaiting it would
    stall the turn until its subprocess or model call finished. This part owns
    the spawned tasks, the concurrency and backlog ceilings, and the drain that
    runs when a session ends.
    """

    # Host-class contract: state owned by `HookManager`.
    if TYPE_CHECKING:
        from zrb.llm.capabilities.hook.execution.executor import ThreadPoolHookExecutor

        _registry: HookRegistry
        _executor: ThreadPoolHookExecutor
        _background_tasks: set[asyncio.Task]
        _background_task_hook: dict[asyncio.Task, HookCallable]
        _bg_semaphore: asyncio.Semaphore | None

    @property
    def has_pending_background_hooks(self) -> bool:
        """True while any fire-and-forget hook task is still running."""
        return any(not task.done() for task in self._background_tasks)

    @property
    def background_tasks(self) -> "set[asyncio.Task]":
        """Fire-and-forget hook tasks currently in flight."""
        return self._background_tasks

    async def shutdown(
        self,
        grace_seconds: float = 2.0,
        *,
        drain: bool = False,
        drain_seconds: float | None = None,
        drain_cap_seconds: float | None = None,
        on_drain: Callable[[list[str]], None] | None = None,
    ) -> list[str]:
        """Drain or cancel pending background hooks; the names of those cancelled.

        With *drain*, pending hooks get *drain_seconds* (default
        *grace_seconds*) to finish, extended to a pending agent hook's own
        timeout, but never past *drain_cap_seconds* when that is given: a
        caller with a person waiting on it names the most it may wait.
        *on_drain* is handed the names of the hooks the drain waits for, before
        it waits, so that caller can say why it is waiting. The stragglers are
        then cancelled and get *grace_seconds* to kill their processes, however
        little drain time was left, and even when the drain itself failed (an
        *on_drain* that cannot write to a closed terminal): that error is
        raised once the stragglers are cancelled.
        """
        pending = [task for task in self._background_tasks if not task.done()]
        try:
            if drain and pending:
                drain_for = grace_seconds if drain_seconds is None else drain_seconds
                await self._drain(
                    pending,
                    self._effective_grace_seconds(drain_for, drain_cap_seconds),
                    on_drain,
                )
        finally:
            cancelled = await self._cancel_background_hooks(grace_seconds)
        return cancelled

    async def _cancel_background_hooks(self, grace_seconds: float) -> list[str]:
        """Cancel the hooks still running; the names of those cancelled."""
        tasks = [task for task in self._background_tasks if not task.done()]
        cancelled = self._get_hook_names(tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await self._settle_background_hooks(grace_seconds)
        # No clear(): the done-callback discards finished tasks, so anything
        # left never settled and has_pending_background_hooks must report it.
        # The semaphore is bound to its loop; a later session builds its own.
        self._bg_semaphore = None
        return cancelled

    async def _drain(
        self,
        pending: list[asyncio.Task],
        seconds: float,
        on_drain: Callable[[list[str]], None] | None,
    ) -> None:
        """Let *pending* finish for *seconds*, telling *on_drain* which they are."""
        if on_drain is not None:
            on_drain(self._get_hook_names(pending))
        await self._settle_background_hooks(seconds)

    def _get_hook_names(self, tasks: list[asyncio.Task]) -> list[str]:
        """The names of the hooks *tasks* run, once each, in order."""
        return _unique([self._get_hook_name(task) for task in tasks])

    def _get_hook_name(self, task: asyncio.Task) -> str:
        hook = self._background_task_hook.get(task)
        if hook is None:
            return "a background hook"
        cfg = self._registry.get_hook_config(hook)
        return cfg.name if cfg is not None else getattr(hook, "__name__", str(hook))

    def _has_spawned_background_hook(
        self, hook: HookCallable, context: HookContext
    ) -> bool:
        """Spawn *hook* as a background task; return False without a running loop."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return False
        if len(self._background_tasks) >= _MAX_PENDING_BG_HOOKS:
            logger.debug(
                "Dropping background hook; %d already pending",
                len(self._background_tasks),
            )
            return True
        task = loop.create_task(self._run_background_hook(hook, context))
        self._background_tasks.add(task)
        self._background_task_hook[task] = hook
        task.add_done_callback(self._background_tasks.discard)
        task.add_done_callback(lambda t: self._background_task_hook.pop(t, None))
        return True

    async def _run_background_hook(
        self, hook: HookCallable, context: HookContext
    ) -> None:
        """Run a fire-and-forget hook under the concurrency semaphore and timeout."""
        if self._bg_semaphore is None:
            # Safe to create here: this runs on the running loop, with no await
            # between the check and the assignment.
            self._bg_semaphore = asyncio.Semaphore(_MAX_CONCURRENT_BG_HOOKS)
        cfg = self._registry.get_hook_config(hook)
        timeout = (
            cfg.timeout
            if (cfg is not None and cfg.timeout is not None)
            else self._executor.default_timeout
        )
        async with self._bg_semaphore:
            try:
                # The hook may read how much of its timeout is left, so an agent
                # hook wraps up while it can still answer rather than being cut
                # off with what it had decided unwritten.
                with hook_deadline(timeout):
                    await asyncio.wait_for(hook(context), timeout=timeout)
            except TimeoutError:
                name = (
                    cfg.name
                    if cfg is not None
                    else getattr(hook, "__name__", str(hook))
                )
                logger.warning(
                    "Background hook '%s' timed out after %ss",
                    name,
                    timeout,
                )
            except asyncio.CancelledError:
                pass
            except Exception:
                logger.debug("Background hook raised", exc_info=True)

    def _effective_grace_seconds(
        self, fallback: float, cap: float | None = None
    ) -> float:
        """Return the drain grace period, extended for pending agent hooks.

        The extension never passes *cap*, when one is given.
        """
        configured = [
            cfg.timeout
            for task in self._background_tasks
            if not task.done()
            and (hook := self._background_task_hook.get(task)) is not None
            and (cfg := self._registry.get_hook_config(hook)) is not None
            and cfg.type == HookType.AGENT
            and cfg.timeout is not None
        ]
        extended = max([fallback, *configured]) if configured else fallback
        return extended if cap is None else min(extended, cap)

    async def _settle_background_hooks(self, timeout: float) -> None:
        """Wait up to *timeout* for the pending background hooks to finish."""
        tasks = [task for task in self._background_tasks if not task.done()]
        if not tasks:
            return
        # INFO, not debug: this wait can run up to an agent hook's own timeout
        # at the exit of a one-shot `zrb llm chat` and would look like a hang.
        logger.info(
            "Waiting up to %ss for %d background hook(s) to finish...",
            timeout,
            len(tasks),
        )
        # `wait`, not `wait_for(gather(...))`: a gather that times out cancels
        # every hook it holds and then waits, unbounded, for them to finish
        # cancelling. Here the stragglers are left running, for `shutdown` to
        # name, cancel, and bound by its grace.
        _done, unsettled = await asyncio.wait(tasks, timeout=timeout)
        if unsettled:
            logger.debug(
                "%d background hook(s) did not settle within %ss",
                len(unsettled),
                timeout,
            )


def _unique(names: list[str]) -> list[str]:
    """*names* in order, each once."""
    return list(dict.fromkeys(names))
