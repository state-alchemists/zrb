"""The fire-and-forget half of `HookManager`: spawn, bound, drain, stop."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from zrb.llm.capabilities.hook.contracts.interface import HookCallable, HookContext
from zrb.llm.capabilities.hook.contracts.types import HookType
from zrb.llm.capabilities.hook.execution.hook_deadline import hook_deadline
from zrb.llm.capabilities.hook.registry import HookRegistry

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
    ) -> None:
        """Drain or cancel pending background hooks.

        With *drain*, pending hooks get *drain_seconds* (default
        *grace_seconds*) to finish, extended to a pending agent hook's own
        timeout. Stragglers are then cancelled and get *grace_seconds* to
        kill their processes, however little drain time was left.
        """
        if drain:
            drain_for = grace_seconds if drain_seconds is None else drain_seconds
            await self._settle_background_hooks(
                self._effective_grace_seconds(drain_for)
            )
        tasks = [task for task in self._background_tasks if not task.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await self._settle_background_hooks(grace_seconds)
        # No clear(): the done-callback discards finished tasks, so anything
        # left never settled and has_pending_background_hooks must report it.
        # The semaphore is bound to its loop; a later session builds its own.
        self._bg_semaphore = None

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

    def _effective_grace_seconds(self, fallback: float) -> float:
        """Return the drain grace period, extended for pending agent hooks."""
        configured = [
            cfg.timeout
            for task in self._background_tasks
            if not task.done()
            and (hook := self._background_task_hook.get(task)) is not None
            and (cfg := self._registry.get_hook_config(hook)) is not None
            and cfg.type == HookType.AGENT
            and cfg.timeout is not None
        ]
        return max([fallback, *configured]) if configured else fallback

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
        try:
            await asyncio.wait_for(
                asyncio.gather(*tasks, return_exceptions=True), timeout=timeout
            )
        except asyncio.TimeoutError:
            logger.debug(
                "%d background hook(s) did not settle within %ss",
                len(tasks),
                timeout,
            )
