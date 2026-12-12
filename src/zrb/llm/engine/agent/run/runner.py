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
    AnyToolConfirmation,
    current_agent_run_scope,
    current_hook_manager,
    current_hook_state_observer,
    current_llm_limiter,
    current_model,
    current_multimodal_model,
    current_nested_run,
    current_small_model,
    current_tool_confirmation,
    current_ui,
    current_yolo,
    get_current_agent_run_scope,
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
from zrb.llm.contracts.util.live_context_block import append_live_context
from zrb.llm.contracts.util.prompt import expand_prompt
from zrb.llm.engine.agent.run.hook_result_extractor import (
    extract_additional_context,
    extract_block_decision,
    extract_continue_decision,
)
from zrb.llm.engine.agent.run.openai_patch import (
    patch_openai_model_response_serialization,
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

# The OpenAI serialization patch is global and idempotent: apply it once per process.
_openai_patched = False

_HOOK_BADGE_KEY_PREFIX = "hook:"


from zrb.llm.engine.agent.run.execution import _execution_loop
from zrb.llm.engine.agent.run.preparation import (
    _apply_multimodal_fallback,
    _paced_model,
    _prepare_history,
)
from zrb.llm.engine.agent.run.turn_output import _prepare_opening_turn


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
    global _openai_patched
    if not _openai_patched:
        patch_openai_model_response_serialization()
        _openai_patched = True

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

    # Explicit arg, else the parent run's policy (sub-agents), else None.
    effective_policy = (
        permission_policy
        if permission_policy is not None
        else current_permission_policy.get()
    )
    # Same rule for the sandbox; None is resolved from CFG at the gate / shell tool.
    effective_sandbox = (
        sandbox_policy if sandbox_policy is not None else current_sandbox_policy.get()
    )

    # Read before this run binds its own scope below.
    nested_run = bool(get_current_agent_run_scope()) if nested is None else nested
    if not nested_run:
        # A top-level turn starts with no reply emotion; `ReplyEmotion` or the
        # structured result fills it. A nested run must not clear the parent's.
        current_reply_emotion.set("")

    # ExitStack keeps set/reset symmetric: if a later bind raises, the vars
    # already bound are still reset, and no unset token is ever reset.
    stack = ExitStack()
    try:
        bind_contextvar(stack, current_ui, effective_ui)
        # A hook that holds the turn says so in the status line. A ContextVar,
        # not state on the manager: one manager can serve concurrent runs, and
        # an observer stored on it would report one run's hooks to another
        # run's screen.
        bind_contextvar(
            stack, current_hook_state_observer, _hook_status_badge(effective_ui)
        )
        bind_contextvar(stack, current_tool_confirmation, effective_tool_confirmation)
        bind_contextvar(stack, current_yolo, effective_yolo)
        bind_contextvar(stack, current_hook_manager, effective_hook_manager)
        # Set by `/model small|multimodal`; most UIs hold none, so readers
        # fall back to CFG on None.
        session = effective_ui.session
        bind_contextvar(stack, current_small_model, session.small_model)
        bind_contextvar(stack, current_multimodal_model, session.multimodal_model)
        # Helpers (summarizer, memory reviewer) fall back to this rather than
        # `CFG.LLM_MODEL`, which after a `/model` switch may lack credentials.
        bind_contextvar(stack, current_model, getattr(agent, "model", None))
        bind_contextvar(stack, current_llm_limiter, limiter)
        # The turn's "step aside" flag: a send-now cuts it, and the shell call
        # that is holding the turn moves its command to the background. A nested
        # run shares its parent's, so a shell inside a sub-agent is reachable by
        # the same key.
        bind_contextvar(stack, current_shell_cut_signal, signal_for_run())
        bind_contextvar(stack, current_agent_run_scope, run_scope or uuid.uuid4().hex)
        # Read by every hook payload (see HookManager.execute_hooks), so a
        # listener can tell this run's events from the turn's: a nested run has
        # no user behind it.
        bind_contextvar(stack, current_nested_run, nested_run)
        bind_contextvar(stack, current_approval_channel, effective_approval_channel)
        bind_contextvar(stack, current_permission_policy, effective_policy)
        bind_contextvar(stack, current_sandbox_policy, effective_sandbox)
        # Passed as `agent.run(deps=...)` for `sandbox_gate`. An explicit run
        # policy is frozen for the run; `None` leaves the gate to resolve from
        # `CFG` per call, which is what lets a `/sandbox` toggle reach an
        # in-flight turn the way it already reaches the shell tool.
        sandbox_deps = effective_sandbox
        # The gate reads this above through `deps`; the status bar is drawn in
        # the UI's task, where the run's context variables are invisible, so the
        # same answer is published on the session and cleared when it ends. A
        # nested run inherits the session's policy and must not speak for it.
        if not nested_run:
            stack.callback(_publish_run_sandbox_policy, effective_ui, None)
            _publish_run_sandbox_policy(
                effective_ui,
                None if effective_sandbox is None else effective_sandbox.enabled,
            )
        # Backstop: EnterWorktree/ExitWorktree own this per tool call; this
        # restores the run-start value so a missed ExitWorktree can't leak the
        # worktree past the run.
        bind_contextvar(stack, active_worktree, active_worktree.get())
        # Per-run agent mode so concurrent runs don't clobber each other; the
        # final mode propagates back on close so an in-run switch persists.
        mode_token, mode_parent = enter_agent_mode_scope()
        stack.callback(exit_agent_mode_scope, mode_token, mode_parent)

        effective_print_fn, effective_event_handler = setup_print_and_events(
            print_fn, event_handler, effective_ui
        )
        effective_event_handler = create_observed_event_handler(
            effective_event_handler, stream_observers
        )

        effective_message = expand_prompt(message) if message else message

        effective_message, message_history, block_reason = await _run_startup_hooks(
            message,
            message_history,
            attachments,
            effective_hook_manager,
            effective_message,
        )
        if block_reason is not None:
            # A UserPromptSubmit hook blocked the prompt.
            return block_reason, message_history

        prompt_content = _get_prompt_content(effective_message, attachments, print_fn)
        prompt_content = await _apply_multimodal_fallback(
            prompt_content, agent, effective_print_fn
        )
        # On the user turn, not the system prompt, so the cacheable prefix
        # stays byte-stable across turns.
        prompt_content = append_live_context(prompt_content, live_context)

        prepared = await _prepare_history(
            agent,
            message_history,
            prompt_content,
            limiter,
            system_prompt,
            print_fn,
            effective_hook_manager,
            # The typed message, not `prompt_content`: a fallback model may have
            # replaced an attachment with its own description of the image, and a
            # stored record must not present that as the user's words.
            typed_prompt=message or "",
        )
        current_history, current_message, merged_opening = _prepare_opening_turn(
            agent, prepared.history, prompt_content
        )

        # The budget is spent per request, not per turn: every tool round asks the
        # model again, so the model is where it is spent.
        paced_model = _paced_model(prepared, agent, limiter, effective_print_fn)

        return await _execution_loop(
            agent=agent,
            current_message=current_message,
            current_history=current_history,
            print_fn=effective_print_fn,
            effective_event_handler=effective_event_handler,
            effective_tool_confirmation=effective_tool_confirmation,
            effective_ui=effective_ui,
            effective_hook_manager=effective_hook_manager,
            effective_approval_channel=effective_approval_channel,
            checkpoint_fn=checkpoint_fn,
            sandbox_deps=sandbox_deps,
            nested_run=nested_run,
            composition=prepared.composition,
            # What the system prompt costs, so the loop's per-round probe measures
            # the history against the same allowance the trigger used.
            system_tokens=prepared.reserved_tokens,
            model=paced_model,
            initial_accumulated=merged_opening,
        )
    finally:
        stack.close()


async def _run_startup_hooks(
    message: str | None,
    message_history: History,
    attachments: Sequence[UserContent | None] | None,
    effective_hook_manager: HookManager,
    effective_message: str | None,
) -> tuple[str | None, History, str | None]:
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
        # lazy: heavy third-party
        from pydantic_ai.messages import ModelRequest, SystemPromptPart

        context_part = SystemPromptPart(content=session_start_context)
        if message_history and isinstance(message_history[0], ModelRequest):
            # Not in place: message_history is the history manager's cached
            # list, so mutating it would re-inject the context every turn.
            first = message_history[0]
            new_first = replace(first, parts=[context_part, *first.parts])
            message_history = [new_first, *message_history[1:]]
        else:
            message_history = [ModelRequest(parts=[context_part])] + message_history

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
        )
    cont = extract_continue_decision(user_prompt_results)
    if cont.stop:
        CFG.LOGGER.debug(f"USER_PROMPT_SUBMIT hook halted the run: {cont.reason}")
        return (
            effective_message,
            message_history,
            cont.reason or "Stopped by hook (continue=false)",
        )

    prompt_context = extract_additional_context(user_prompt_results)
    if prompt_context:
        CFG.LOGGER.debug(
            f"USER_PROMPT_SUBMIT hook provided additionalContext: {prompt_context[:100]}..."
        )
        if effective_message:
            effective_message = f"{prompt_context}\n\n{effective_message}"
        else:
            effective_message = prompt_context

    return effective_message, message_history, None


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
