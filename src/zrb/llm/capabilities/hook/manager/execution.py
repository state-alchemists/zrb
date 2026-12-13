"""Running the hook chain an event applies to, and the results a caller reads back."""

from __future__ import annotations

import logging
import os
from collections.abc import Callable
from contextvars import ContextVar
from typing import TYPE_CHECKING

from zrb.config.config import CFG
from zrb.llm.capabilities.hook.contracts.interface import (
    HookCallable,
    HookContext,
    HookResult,
)
from zrb.llm.capabilities.hook.contracts.schema import CommandHookConfig, HookConfig
from zrb.llm.capabilities.hook.contracts.types import (
    BLOCKING_EVENTS,
    HookEvent,
    HookType,
)
from zrb.llm.capabilities.hook.execution.executor import (
    HookExecutionResult,
    ThreadPoolHookExecutor,
)
from zrb.llm.capabilities.hook.execution.matcher import evaluate_matchers
from zrb.llm.capabilities.hook.registry import HookRegistry
from zrb.llm.contracts.shared.agent_state import (
    current_hook_state_observer,
    get_current_agent_run_scope,
    is_current_run_nested,
)

logger = logging.getLogger(__name__)

# The run scopes currently inside `execute_hooks`. A hook can fire another
# chain in the same run (an agent hook's tool call is a PreToolUse chain), and
# a background hook inherits its spawning chain's context. Only the outermost
# chain shows a name: an inner chain's completion would otherwise clear the
# name of the hook that is still holding the turn.
_active_hook_scopes: ContextVar[frozenset[str]] = ContextVar(
    "active_hook_scopes", default=frozenset()
)

# Stand-in (priority 0) for hooks with no config, e.g. manually registered.
# Never mutated, so one shared instance is safe.
_DEFAULT_HOOK_CONFIG = HookConfig(
    name="default",
    events=[],
    type=HookType.COMMAND,
    config=CommandHookConfig(command=""),
    priority=0,
)


def _ignore_hook_state(name: str, running: bool) -> None:
    """The reporter a nested chain uses: it does not touch the status line."""


class HookManagerExecution:
    """Runs the hooks an event applies to and applies the stop rules.

    Ordering, the block/stop semantics and the flattening of a typed hook
    result into the map a caller reads are here. Which hooks exist, and where
    they came from, belongs to the host manager; spawning a fire-and-forget
    hook belongs to `HookManagerBackground`.
    """

    # Host-class contract: state and methods owned by `HookManager`.
    if TYPE_CHECKING:
        _registry: HookRegistry
        _executor: ThreadPoolHookExecutor

        def _ensure_loaded(self) -> None: ...

        def _spawn_background_hook(
            self, hook: HookCallable, context: HookContext
        ) -> bool: ...

    async def execute_hooks(
        self,
        event: HookEvent,
        event_data: object,
        session_id: str | None = None,
        metadata: dict[str, object] | None = None,
        cwd: str | None = None,
        transcript_path: str | None = None,
        permission_mode: str = "default",
        **kwargs,
    ) -> list[HookExecutionResult]:
        """Execute hooks registered for *event* and return their results."""
        # Global kill-switch: no hook fires and the filesystem is never scanned.
        if not CFG.HOOKS_ENABLED:
            return []

        self._ensure_loaded()

        if metadata is None:
            metadata = {}

        if isinstance(event_data, dict):
            # Every payload says which run it belongs to, so a listener can tell
            # a hook's own run (the memory reviewer, a sub-agent) from the user's
            # turn without each call site remembering to say so. A caller that
            # states it explicitly wins: `Stop` payloads carry their own, and a
            # test can hand one in.
            event_data = {"nested_run": is_current_run_nested(), **event_data}

        context = HookContext(
            event=event,
            event_data=event_data,
            session_id=session_id,
            metadata=metadata,
            cwd=cwd or os.getcwd(),
            transcript_path=transcript_path,
            permission_mode=permission_mode,
            hook_event_name=event.value,
        )

        for key, value in kwargs.items():
            if hasattr(context, key):
                setattr(context, key, value)

        results: list[HookExecutionResult] = []

        hooks_to_run = self._registry.get_global_hooks() + self._registry.get_hooks(
            event
        )

        if not hooks_to_run:
            return results

        hooks_to_run = self._sort_hooks_by_priority(hooks_to_run)

        scope = get_current_agent_run_scope()
        active_scopes = _active_hook_scopes.get()
        reporter = (
            self._report_hook_state
            if scope not in active_scopes
            else _ignore_hook_state
        )
        token = _active_hook_scopes.set(active_scopes | {scope})
        try:
            # Sequential, not concurrent: a hook may block or stop the chain.
            for i, hook in enumerate(hooks_to_run):
                result, stop = await self._run_one_hook(
                    i, hook, event, context, reporter
                )
                if result is not None:
                    results.append(result)
                if stop:
                    return results
        finally:
            _active_hook_scopes.reset(token)

        return results

    def _sort_hooks_by_priority(self, hooks: list[HookCallable]) -> list[HookCallable]:
        """Higher `priority` runs first; a hook with no config sorts as 0."""
        return sorted(
            hooks,
            key=lambda h: self._registry.get_hook_config(
                h, _DEFAULT_HOOK_CONFIG
            ).priority,
            reverse=True,
        )

    async def _run_one_hook(
        self,
        index: int,
        hook: HookCallable,
        event: HookEvent,
        context: HookContext,
        report_state: Callable[[str, bool], None],
    ) -> tuple[HookExecutionResult | None, bool]:
        """Run one hook and return `(result, stop)`."""
        config = self._registry.get_hook_config(hook)
        timeout = config.timeout if config else None

        # Async command and agent hooks are fire-and-forget on the persistent
        # loop: awaiting them would stall the agent until the subprocess (and
        # its children) or LLM call finishes. They cannot block or contribute
        # additionalContext, so they record no result.
        is_background_eligible = (
            config is not None
            and config.is_async
            and config.type in (HookType.COMMAND, HookType.AGENT)
        )
        if is_background_eligible and config is not None:
            # Match before spawning: a spawned-then-rejected agent hook would
            # still extend `_effective_grace_seconds`'s drain for every other
            # pending hook.
            if not evaluate_matchers(config.matchers, context):
                return None, False
            if self._spawn_background_hook(hook, context):
                return None, False
            # No running loop (rare sync caller) — fall through to the
            # executor so the hook still runs, just synchronously.

        name = config.name if config is not None else getattr(hook, "__name__", "hook")
        report_state(name, True)
        try:
            result = await self._dispatch_hook(hook, context, config, timeout)
        except Exception as e:
            logger.error(
                f"Error executing hook {index} for event {event}: {e}",
                exc_info=True,
            )
            return HookExecutionResult(success=False, error=str(e), exit_code=1), False
        finally:
            report_state(name, False)

        # A block (exit code 2) halts the chain only for blockable events,
        # matching Claude Code.
        if result.blocked or result.exit_code == 2:
            if event in BLOCKING_EVENTS:
                logger.info(
                    f"Hook blocked execution. Stopping further hooks for event {event}."
                )
                return result, True
            logger.debug(
                f"Hook returned a block for non-blocking event {event}; "
                "ignoring block and continuing remaining hooks."
            )

        # continue=false stops processing for every event.
        if not result.continue_execution:
            logger.info(f"Hook requested stop of all processing for event {event}.")
            return result, True

        return result, False

    def _report_hook_state(self, name: str, running: bool) -> None:
        """Tell the run's observer a hook started (*running*) or finished.

        Read from the ContextVar rather than from the manager: a manager can be
        shared by concurrent runs, and an observer stored on it would report
        one run's hooks to another run's status line. Only the outermost chain
        in a run reports: a nested chain is work the named hook started, and a
        background hook's chain outlives the turn.
        """
        observer = current_hook_state_observer.get()
        if observer is not None:
            observer(name, running)

    async def _dispatch_hook(
        self,
        hook: HookCallable,
        context: HookContext,
        config: HookConfig | None,
        timeout: float | None,
    ) -> HookExecutionResult:
        """Run *hook* where its kind belongs: an agent hook on this loop, a
        command hook on a pool thread.

        An agent hook is a model call, and the run's model owns an HTTP client
        bound to this loop: on a pool thread's own loop its first request dies
        of a cross-loop socket. A command hook keeps the pool, which is what
        bounds a subprocess and a synchronous hook.
        """
        if config is not None and config.type == HookType.AGENT:
            return await self._executor.run_inline(hook, context, timeout=timeout)
        return await self._executor.execute_hook(hook, context, timeout=timeout)

    async def execute_hooks_simple(
        self,
        event: HookEvent,
        event_data: object,
        session_id: str | None = None,
        metadata: dict[str, object] | None = None,
    ) -> list[HookResult]:
        """Run hooks and flatten their typed results into `HookResult` objects."""
        exec_results = await self.execute_hooks(
            event=event,
            event_data=event_data,
            session_id=session_id,
            metadata=metadata,
        )

        results: list[HookResult] = []
        for exec_result in exec_results:
            result = HookResult(
                success=exec_result.success,
                output=exec_result.message or exec_result.error,
                data=exec_result.data,
                modifications=_hook_modifications(exec_result),
                should_stop=exec_result.blocked or not exec_result.continue_execution,
            )
            results.append(result)

        return results


def _hook_modifications(exec_result: HookExecutionResult) -> dict[str, object]:
    """Flatten a hook's typed result fields into a `HookResult` modifications map."""
    modifications: dict[str, object] = (
        exec_result.data.copy() if exec_result.data else {}
    )

    if exec_result.decision:
        modifications["decision"] = exec_result.decision
    if exec_result.reason:
        modifications["reason"] = exec_result.reason
    if exec_result.permission_decision:
        modifications["permissionDecision"] = exec_result.permission_decision
    if exec_result.permission_decision_reason:
        modifications["permissionDecisionReason"] = (
            exec_result.permission_decision_reason
        )
    if exec_result.additional_context:
        modifications["additionalContext"] = exec_result.additional_context
    if exec_result.updated_input is not None:
        modifications["updatedInput"] = exec_result.updated_input
    if exec_result.system_message:
        modifications["systemMessage"] = exec_result.system_message
    if not exec_result.continue_execution:
        modifications["continue"] = False
    if exec_result.suppress_output:
        modifications["suppressOutput"] = True
    if exec_result.hook_specific_output:
        modifications["hookSpecificOutput"] = exec_result.hook_specific_output

    return modifications
