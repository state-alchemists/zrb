"""Running the hook chain an event applies to, and the results a caller reads back."""

from __future__ import annotations

import logging
import time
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
from zrb.llm.contracts.shared.ambient_state import get_effective_cwd, in_working_dir
from zrb.llm.contracts.shared.turn_trace import trace_event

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

        def _has_spawned_background_hook(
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
        hooks_to_run = self._registry.get_global_hooks() + self._registry.get_hooks(
            event
        )
        if not hooks_to_run:
            return []

        context = _create_hook_context(
            event,
            event_data,
            session_id,
            metadata if metadata is not None else {},
            cwd or get_effective_cwd(),
            transcript_path,
            permission_mode,
            kwargs,
        )
        return await self._run_hook_chain(
            self._sort_hooks_by_priority(hooks_to_run), event, context
        )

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

    async def _run_hook_chain(
        self, hooks: list[HookCallable], event: HookEvent, context: HookContext
    ) -> list[HookExecutionResult]:
        scope = get_current_agent_run_scope()
        active_scopes = _active_hook_scopes.get()
        report_state = (
            self._report_hook_state
            if scope not in active_scopes
            else _ignore_hook_state
        )
        results: list[HookExecutionResult] = []
        token = _active_hook_scopes.set(active_scopes | {scope})
        try:
            with in_working_dir(context.cwd):
                # Sequential, not concurrent: a hook may block or stop the chain.
                for index, hook in enumerate(hooks):
                    result, should_stop = await self._run_one_hook(
                        index, hook, event, context, report_state
                    )
                    if result is not None:
                        results.append(result)
                    if should_stop:
                        break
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
        if self._is_handled_in_background(hook, config, context):
            return None, False

        timeout = config.timeout if config else None
        name = config.name if config is not None else getattr(hook, "__name__", "hook")
        report_state(name, True)
        started_at = time.monotonic()
        try:
            result = await self._dispatch_hook(hook, context, config, timeout)
        except Exception as e:
            logger.error(
                f"Error executing hook {index} for event {event}: {e}",
                exc_info=True,
            )
            result = HookExecutionResult(success=False, error=str(e), exit_code=1)
            _trace_hook(event, name, config, started_at, result)
            return result, False
        finally:
            report_state(name, False)

        _trace_hook(event, name, config, started_at, result)
        return result, _should_stop_hook_chain(event, result)

    def _is_handled_in_background(
        self,
        hook: HookCallable,
        config: HookConfig | None,
        context: HookContext,
    ) -> bool:
        if (
            config is None
            or not config.is_async
            or config.type not in (HookType.COMMAND, HookType.AGENT)
        ):
            return False
        if not evaluate_matchers(config.matchers, context):
            return True
        return self._has_spawned_background_hook(hook, context)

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


def _create_hook_context(
    event: HookEvent,
    event_data: object,
    session_id: str | None,
    metadata: dict[str, object],
    cwd: str,
    transcript_path: str | None,
    permission_mode: str,
    overrides: dict[str, object],
) -> HookContext:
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
        cwd=cwd,
        transcript_path=transcript_path,
        permission_mode=permission_mode,
        hook_event_name=event.value,
    )
    for key, value in overrides.items():
        if hasattr(context, key):
            setattr(context, key, value)
    return context


def _trace_hook(
    event: HookEvent,
    name: str,
    config: HookConfig | None,
    started_at: float,
    result: HookExecutionResult,
) -> None:
    """Trace one hook that ran: who, how long, and what it did to the turn.

    A hook has no origin recorded (a built-in, a plugin and a file all register
    the same way), so its `type` and `priority` are what tell them apart.
    """
    trace_event(
        "hook",
        event=event.value,
        hook=name,
        type=config.type.value if config is not None else "callable",
        priority=config.priority if config is not None else 0,
        duration_ms=int((time.monotonic() - started_at) * 1000),
        outcome=_hook_outcome(result),
    )


def _hook_outcome(result: HookExecutionResult) -> str:
    """What the hook did to the turn.

    One of `error`, `blocked` (a Stop block is the finish nudge), `stopped`,
    `denied`, `context` or `none`.
    """
    if result.blocked or result.exit_code == 2 or result.decision == "block":
        return "blocked"
    if not result.success:
        return "error"
    if not result.continue_execution:
        return "stopped"
    if result.permission_decision == "deny":
        return "denied"
    if (
        result.additional_context
        or result.system_message
        or result.updated_input is not None
    ):
        return "context"
    return "none"


def _ignore_hook_state(name: str, running: bool) -> None:
    """The reporter a nested chain uses: it does not touch the status line."""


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


# Only a deny is final. An `allow` or an `ask` from an earlier hook must not cut
# off a later one: plugins finish in no fixed order, so first-wins would let the
# order they happen to run in decide policy, and a permissive answer would silence
# a stricter check that had not run yet.
_CHAIN_STOPPING_PRE_TOOL_DECISIONS = frozenset({"deny"})


def _pre_tool_permission_decision(result: HookExecutionResult) -> str | None:
    hso = result.hook_specific_output or {}
    decision = hso.get("permissionDecision") or result.permission_decision
    return decision if isinstance(decision, str) else None


def _should_stop_hook_chain(event: HookEvent, result: HookExecutionResult) -> bool:
    if result.blocked or result.exit_code == 2:
        if event in BLOCKING_EVENTS:
            logger.info(
                f"Hook blocked execution. Stopping further hooks for event {event}."
            )
            return True
        logger.debug(
            f"Hook returned a block for non-blocking event {event}; "
            "ignoring block and continuing remaining hooks."
        )
    if event is HookEvent.PRE_TOOL_USE and (
        result.decision == "block"
        or _pre_tool_permission_decision(result) in _CHAIN_STOPPING_PRE_TOOL_DECISIONS
    ):
        logger.info(
            "PreToolUse hook made a final permission decision. "
            f"Stopping further hooks for event {event}."
        )
        return True
    if not result.continue_execution:
        logger.info(f"Hook requested stop of all processing for event {event}.")
        return True
    return False
