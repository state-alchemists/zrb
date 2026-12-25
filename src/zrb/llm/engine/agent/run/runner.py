"""LLM agent run loop: drives `pydantic_ai.Agent`, sanitizes history, retries.

`run_agent()` binds the run's `ContextVar`s (defined in `zrb.llm.contracts.shared.agent_state`)
on entry and resets them on exit. History sanitization and the OpenAI patch
are explained in docs/technical-specs/llm-history-sanitization.md.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable, Sequence
from contextlib import ExitStack
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from zrb.config.config import CFG
from zrb.llm.capabilities.approval.approval_channel import current_approval_channel
from zrb.llm.capabilities.hook.contracts.types import HookEvent
from zrb.llm.capabilities.hook.manager import HookManager
from zrb.llm.capabilities.permission.state import (
    current_permission_policy,
    enter_agent_mode_scope,
    exit_agent_mode_scope,
)
from zrb.llm.capabilities.sandbox.state import current_sandbox_policy
from zrb.llm.contracts.config.limiter import LLMLimiter
from zrb.llm.contracts.shared.agent_state import (
    UNBOUND_PARENT_RUN,
    AnyToolConfirmation,
    RunScope,
    current_agent_run_scope,
    current_hook_manager,
    current_hook_state_observer,
    current_llm_limiter,
    current_model,
    current_multimodal_model,
    current_nested_run,
    current_run_scope,
    current_small_model,
    current_tool_confirmation,
    current_turn_id,
    current_ui,
    current_yolo,
    get_current_agent_run_scope,
    get_current_run_scope,
    pending_turn_id,
)
from zrb.llm.contracts.shared.ambient_state import (
    active_worktree,
    current_reply_emotion,
)
from zrb.llm.contracts.shared.shell_cut import (
    current_shell_cut_signal,
    signal_for_run,
)
from zrb.llm.contracts.shared.stream_observer import (
    StreamObserver,
    create_observed_event_handler,
)
from zrb.llm.contracts.util.live_context_block import (
    add_hook_context,
    append_live_context,
)
from zrb.llm.contracts.util.prompt import expand_prompt
from zrb.llm.engine.agent.run.environment import RunEnvironment
from zrb.llm.engine.agent.run.execution import run_execution_loop
from zrb.llm.engine.agent.run.hook_result_extractor import (
    extract_additional_context,
    extract_block_decision,
    extract_continue_decision,
)
from zrb.llm.engine.agent.run.openai_patch import (
    needs_openai_patch,
    patch_openai_model_response_serialization,
)
from zrb.llm.engine.agent.run.preparation import (
    _apply_multimodal_fallback,
    _has_leading_system_context,
    _paced_model,
    _prepare_history,
)
from zrb.llm.engine.agent.run.prompt_content import (
    get_prompt_content as _get_prompt_content,
)
from zrb.llm.engine.agent.run.setup import (
    bind_contextvar,
    log_startup,
    resolve_context_dependencies,
    setup_print_and_events,
)
from zrb.llm.engine.agent.run.turn_output import _prepare_opening_turn

if TYPE_CHECKING:

    from pydantic_ai import Agent
    from pydantic_ai.messages import UserContent

    from zrb.llm.capabilities.approval.any_approval_channel import AnyApprovalChannel
    from zrb.llm.capabilities.permission.policy import PermissionPolicy
    from zrb.llm.capabilities.sandbox.policy import SandboxPolicy
    from zrb.llm.engine.agent.run.typing_aliases import (
        CheckpointFn,
        History,
        PrintFn,
        StreamEventHandler,
    )
    from zrb.llm.presentation.ui.any_ui import AnyUI

    # What a run hands back: the model's output (typed by the agent's own
    # `output_type`, so unknowable here) and the history it produced.
    AgentRunOutput = tuple[Any, History]

# The OpenAI serialization patch is global and idempotent: apply it once per process,
# on the first run whose model may serialize through the OpenAI chat model.
_openai_patched = False

_HOOK_BADGE_KEY_PREFIX = "hook:"

# Labels the `UserPromptSubmit` hook's context inside the turn's `<live-context>`.
_PROMPT_HOOK_SOURCE = HookEvent.USER_PROMPT_SUBMIT.value


async def run_agent(
    agent: "Agent[None, Any]",
    message: str | None,
    message_history: History,
    limiter: LLMLimiter,
    attachments: Sequence[UserContent | None] | None = None,
    print_fn: PrintFn = print,
    event_handler: StreamEventHandler | None = None,
    tool_confirmation: AnyToolConfirmation = None,
    ui: AnyUI | list[AnyUI] | None = None,
    hook_manager: HookManager | None = None,
    # None = inherit from the parent run's YOLO context (what an unconfigured
    # nested helper agent wants); False = force approval prompts even inside a
    # YOLO parent; True = skip confirmations outright.
    yolo: bool | None = None,
    approval_channel: "AnyApprovalChannel | None" = None,
    system_prompt: str = "",
    live_context: str = "",
    permission_policy: "PermissionPolicy | None" = None,
    sandbox_policy: "SandboxPolicy | None" = None,
    checkpoint_fn: CheckpointFn | None = None,
    run_scope: str = "",
    nested: bool | None = None,
    stream_observers: "Sequence[StreamObserver] | None" = None,
) -> AgentRunOutput:
    """Run the agent with rate limiting, history management and confirmations.

    Returns (result_output, new_message_history).

    `checkpoint_fn` is fired in the background after every tool-call round
    trip, so a caller persisting history sees progress mid-turn.
    `run_scope` identifies the run to conversation-scoped tools (session name
    for a top-level chat, a per-delegation id for a sub-agent); empty means a
    fresh id. `nested` marks a delegated sub-agent's run; None infers it from
    whether another run is bound. `stream_observers` see every streamed event
    after the event handler; sub-agent runs do not inherit them.
    """
    _ensure_openai_patched(agent)
    env = _resolve_run_environment(
        ui,
        tool_confirmation,
        yolo,
        approval_channel,
        hook_manager,
        permission_policy,
        sandbox_policy,
        nested,
    )
    if not env.nested:
        # A top-level turn starts with no reply emotion; `ReplyEmotion` or the
        # structured result fills it. A nested run must not clear the parent's.
        current_reply_emotion.set("")

    stack = ExitStack()
    try:
        _bind_run_context(stack, agent, limiter, env, run_scope)
        effective_print_fn, effective_event_handler = setup_print_and_events(
            print_fn, event_handler, env.ui
        )
        effective_event_handler = create_observed_event_handler(
            effective_event_handler, stream_observers
        )

        effective_message = expand_prompt(message) if message else message
        (
            effective_message,
            message_history,
            block_reason,
            hook_context,
        ) = await _run_startup_hooks(
            message,
            message_history,
            attachments,
            env.hook_manager,
            effective_message,
        )
        if block_reason is not None:
            return block_reason, message_history
        # The hook's context rides in the turn's `<live-context>` block, labelled
        # as a hook's, so the user's own message is sent, stored and shown as typed.
        live_context = add_hook_context(live_context, hook_context, _PROMPT_HOOK_SOURCE)

        prompt_content = _get_prompt_content(effective_message, attachments, print_fn)
        prompt_content = await _apply_multimodal_fallback(
            prompt_content, agent, effective_print_fn
        )
        prompt_content = append_live_context(prompt_content, live_context)

        prepared = await _prepare_history(
            agent,
            message_history,
            prompt_content,
            limiter,
            system_prompt,
            print_fn,
            env.hook_manager,
            typed_prompt=message or "",
        )
        current_history, current_message, merged_opening = _prepare_opening_turn(
            agent, prepared.history, prompt_content
        )
        return await run_execution_loop(
            agent=agent,
            current_message=current_message,
            current_history=current_history,
            env=env,
            print_fn=effective_print_fn,
            event_handler=effective_event_handler,
            checkpoint_fn=checkpoint_fn,
            composition=prepared.composition,
            system_tokens=prepared.reserved_tokens,
            model=_paced_model(prepared, agent, limiter, effective_print_fn),
            initial_accumulated=merged_opening,
        )
    finally:
        stack.close()


def _ensure_openai_patched(agent: "Agent[None, Any]") -> None:
    global _openai_patched
    if not _openai_patched and needs_openai_patch(agent.model):
        patch_openai_model_response_serialization()
        _openai_patched = True


def _resolve_run_environment(
    ui: "AnyUI | list[AnyUI] | None",
    tool_confirmation: AnyToolConfirmation,
    yolo: bool | None,
    approval_channel: "AnyApprovalChannel | None",
    hook_manager: HookManager | None,
    permission_policy: "PermissionPolicy | None",
    sandbox_policy: "SandboxPolicy | None",
    nested: bool | None,
) -> RunEnvironment:
    """Fill what the caller left out from the parent run's ambient state."""
    (
        effective_ui,
        effective_tool_confirmation,
        effective_yolo,
        effective_approval_channel,
        effective_hook_manager,
    ) = resolve_context_dependencies(
        ui, tool_confirmation, yolo, approval_channel, hook_manager
    )
    log_startup(
        tool_confirmation,
        effective_tool_confirmation,
        approval_channel,
        effective_approval_channel,
    )
    return RunEnvironment(
        ui=effective_ui,
        tool_confirmation=effective_tool_confirmation,
        yolo=effective_yolo,
        approval_channel=effective_approval_channel,
        hook_manager=effective_hook_manager,
        # Explicit arg, else the parent run's policy (sub-agents), else None.
        permission_policy=(
            permission_policy
            if permission_policy is not None
            else current_permission_policy.get()
        ),
        # None is resolved from CFG at the gate / shell tool.
        sandbox_policy=(
            sandbox_policy
            if sandbox_policy is not None
            else current_sandbox_policy.get()
        ),
        # Read before this run binds its own scope.
        nested=bool(get_current_agent_run_scope()) if nested is None else nested,
    )


def _bind_run_context(
    stack: ExitStack,
    agent: "Agent[None, Any]",
    limiter: LLMLimiter,
    env: RunEnvironment,
    run_scope: str,
) -> None:
    """Bind per-run ContextVars and scopes onto *stack* for symmetric teardown.

    The run's `RunScope` is bound beside the per-field variables, from the same
    values, until their readers have moved to it.
    """
    session = env.ui.session
    scope = RunScope(
        ui=env.ui,
        tool_confirmation=env.tool_confirmation,
        yolo=env.yolo,
        approval_channel=env.approval_channel,
        hook_manager=env.hook_manager,
        limiter=limiter,
        model=getattr(agent, "model", None),
        small_model=session.small_model,
        multimodal_model=session.multimodal_model,
        run_id=run_scope or uuid.uuid4().hex,
        # A run explicitly marked top-level (`nested=False`) has no parent even
        # inside another run; a nested one chains to the run it started in.
        parent=(
            (get_current_run_scope() or UNBOUND_PARENT_RUN) if env.nested else None
        ),
        turn_id=pending_turn_id.get() or uuid.uuid4().hex,
    )
    bind_contextvar(stack, current_run_scope, scope)
    bind_contextvar(stack, current_ui, scope.ui)
    bind_contextvar(stack, current_hook_state_observer, _hook_status_badge(env.ui))
    bind_contextvar(stack, current_tool_confirmation, scope.tool_confirmation)
    bind_contextvar(stack, current_yolo, scope.yolo)
    bind_contextvar(stack, current_hook_manager, scope.hook_manager)
    bind_contextvar(stack, current_small_model, scope.small_model)
    bind_contextvar(stack, current_multimodal_model, scope.multimodal_model)
    bind_contextvar(stack, current_model, scope.model)
    bind_contextvar(stack, current_llm_limiter, scope.limiter)
    bind_contextvar(stack, current_shell_cut_signal, signal_for_run())
    bind_contextvar(stack, current_agent_run_scope, scope.run_id)
    bind_contextvar(stack, current_nested_run, env.nested)
    bind_contextvar(stack, current_turn_id, scope.turn_id)
    bind_contextvar(stack, pending_turn_id, "")
    bind_contextvar(stack, current_approval_channel, scope.approval_channel)
    bind_contextvar(stack, current_permission_policy, env.permission_policy)
    bind_contextvar(stack, current_sandbox_policy, env.sandbox_policy)
    if not env.nested:
        stack.callback(_publish_run_sandbox_policy, env.ui, None)
        _publish_run_sandbox_policy(
            env.ui,
            None if env.sandbox_policy is None else env.sandbox_policy.enabled,
        )
    # Restore run-start worktree on exit so a missed ExitWorktree never leaks.
    bind_contextvar(stack, active_worktree, active_worktree.get())
    mode_token, mode_parent = enter_agent_mode_scope()
    stack.callback(exit_agent_mode_scope, mode_token, mode_parent)


async def _run_startup_hooks(
    message: str | None,
    message_history: History,
    attachments: Sequence[UserContent | None] | None,
    effective_hook_manager: HookManager,
    effective_message: str | None,
) -> tuple[str | None, History, str | None, str]:
    """Fire SessionStart and UserPromptSubmit.

    Returns ``(message, history, block_reason, hook_context)``. *message* is
    never changed by a hook; *hook_context* is the `UserPromptSubmit` hook's
    `additionalContext` (``""`` when none), for the caller to carry in the
    turn's live context rather than in the user's words.
    """
    session_start_results = await effective_hook_manager.execute_hooks(
        HookEvent.SESSION_START,
        {
            "message": message,
            "history": message_history,
            "attachments": attachments,
        },
        source="resume" if message_history else "startup",
    )

    session_start_context = extract_additional_context(session_start_results)
    if session_start_context:
        CFG.LOGGER.debug(
            f"SESSION_START hook provided additionalContext: {session_start_context[:100]}..."
        )
        message_history = _with_session_context(message_history, session_start_context)

    user_prompt_results = await effective_hook_manager.execute_hooks(
        HookEvent.USER_PROMPT_SUBMIT,
        {
            "original_message": message,
            "expanded_message": effective_message,
            "attachments": attachments,
        },
        # Feeds UserPromptSubmit matchers, CLAUDE_PROMPT and the stdin payload.
        prompt=effective_message if effective_message is not None else message,
    )

    # Block (exit 2 / decision="block") or halt (continue=false) both end the
    # turn before the model is called.
    block = extract_block_decision(user_prompt_results)
    if block.blocked:
        CFG.LOGGER.debug(f"USER_PROMPT_SUBMIT hook blocked the prompt: {block.reason}")
        return (
            effective_message,
            message_history,
            block.reason or "Prompt blocked by hook",
            "",
        )
    cont = extract_continue_decision(user_prompt_results)
    if cont.stop:
        CFG.LOGGER.debug(f"USER_PROMPT_SUBMIT hook halted the run: {cont.reason}")
        return (
            effective_message,
            message_history,
            cont.reason or "Stopped by hook (continue=false)",
            "",
        )

    prompt_context = extract_additional_context(user_prompt_results) or ""
    if prompt_context:
        CFG.LOGGER.debug(
            f"USER_PROMPT_SUBMIT hook provided additionalContext: {prompt_context[:100]}..."
        )

    return effective_message, message_history, None, prompt_context


def _with_session_context(message_history: History, context: str) -> History:
    """`message_history` opened with the SessionStart hook's *context*.

    Not in place: `message_history` is the history manager's cached list. The
    turn saves the history with this context in it and SessionStart fires every
    turn, so a context the history already opens with is not added again.
    """
    if _has_leading_system_context(message_history, context):
        return message_history
    # lazy: heavy third-party
    from pydantic_ai.messages import ModelRequest, SystemPromptPart

    context_part = SystemPromptPart(content=context)
    if message_history and isinstance(message_history[0], ModelRequest):
        first = message_history[0]
        new_first = replace(first, parts=[context_part, *first.parts])
        return [new_first, *message_history[1:]]
    return [ModelRequest(parts=[context_part]), *message_history]


def _hook_status_badge(ui: "AnyUI") -> Callable[[str, bool], None]:
    """Make the status line name the hook holding the turn.

    The Stop chain runs after the answer is complete, so a judge reading it
    for half a minute is a screen that has stopped talking with no sign of
    why. Nothing is drawn for a background hook: it outlives the turn, and a
    badge for it would describe something no longer happening.

    The key names the run, not the feature: two runs can share one screen — a
    turn and the sub-agent it delegated — and a shared key would let whichever
    finished first clear the other's name while its hook was still running.

    Scheduled on the loop rather than called where the hook is about to run: a
    status line must never be able to fail a hook chain, and a callback that
    raises is reported to the loop's handler instead of unwinding through the
    hook.
    """

    def report(name: str, running: bool) -> None:
        text = name if running else None
        key = _HOOK_BADGE_KEY_PREFIX + get_current_agent_run_scope()
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            # No loop, no turn to break — and no live screen to draw on.
            return
        loop.call_soon(ui.display.set_status_badge, key, text)

    return report


def _publish_run_sandbox_policy(
    effective_ui: AnyUI | None, is_enabled: bool | None
) -> None:
    """Tell the session what this run is contained by, for whatever draws it.

    Best-effort like `_set_active_run_context`: a UI that does not carry the
    tools role refuses the attribute, and `None` is the honest answer for a run
    that was given no policy of its own.
    """
    if effective_ui is None:
        return
    try:
        setattr(effective_ui, "sandbox_run_policy", is_enabled)
    except AttributeError:
        pass
