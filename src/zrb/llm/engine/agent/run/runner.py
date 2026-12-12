"""LLM agent run loop: drives `pydantic_ai.Agent`, sanitizes history, retries.

`run_agent()` binds the run's `ContextVar`s (defined in `zrb.llm.contracts.shared.agent_state`)
on entry and resets them on exit. History sanitization and the OpenAI patch
are explained in docs/technical-specs/llm-history-sanitization.md.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Callable, Collection, Sequence
from contextlib import ExitStack
from dataclasses import dataclass, is_dataclass, replace
from datetime import datetime
from typing import TYPE_CHECKING, Any, cast

from zrb.config.config import CFG
from zrb.llm.capabilities.approval.approval_channel import current_approval_channel
from zrb.llm.capabilities.hook.contracts.types import HookEvent
from zrb.llm.capabilities.hook.manager import HookManager
from zrb.llm.capabilities.hook.turn_evidence import turn_changed_paths, turn_wrote_files
from zrb.llm.capabilities.permission.state import (
    current_permission_policy,
    enter_agent_mode_scope,
    exit_agent_mode_scope,
)
from zrb.llm.capabilities.sandbox.state import current_sandbox_policy
from zrb.llm.contracts.config.limiter import LLMLimiter, get_run_llm_limiter
from zrb.llm.contracts.config.model_resolver import resolve_configured_multimodal_model
from zrb.llm.contracts.shared.agent_state import (
    AnyToolConfirmation,
    current_agent_run_scope,
    current_answer_presenter,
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
from zrb.llm.contracts.shared.message import ensure_alternating_roles
from zrb.llm.contracts.shared.request_log import (
    REASON_CONTINUE,
    REASON_OPENING,
    REASON_RESUME,
    REASON_RETRY,
    record_round_requests,
)
from zrb.llm.contracts.shared.shell_cut import (
    current_shell_cut_signal,
    get_run_shell_cut_signal,
    signal_for_run,
)
from zrb.llm.contracts.shared.stream_observer import (
    StreamObserver,
    create_observed_event_handler,
)
from zrb.llm.contracts.shared.usage_log import (
    ContextComposition,
    RoundBudget,
    count_tool_calls,
    get_elapsed_ms,
    record_usage,
)
from zrb.llm.contracts.util.live_context_block import append_live_context
from zrb.llm.contracts.util.prompt import expand_prompt
from zrb.llm.contracts.util.spoken_reply import (
    OUTPUT_TOOL_NAME,
    SpokenReply,
    describe_output_call,
    render_spoken_reply,
    reply_from_body,
    spoken_line_from_body,
)
from zrb.llm.engine.agent.run.checkpoint_writer import (
    CheckpointWriter,
    create_checkpoint_writer,
    drain_checkpoints,
)
from zrb.llm.engine.agent.run.deferred_calls import (
    process_deferred_requests,
    rebuild_for_denials,
)
from zrb.llm.engine.agent.run.error_classifier import (
    add_credential_hint,
    classify_error_type,
)
from zrb.llm.engine.agent.run.history_utils import (
    history_through_deferred_returns,
    history_without_trailing_response,
    is_empty_completion,
    merge_consecutive_messages,
    sanitize_history,
)
from zrb.llm.engine.agent.run.hook_result_extractor import (
    extract_additional_context,
    extract_block_decision,
    extract_continue_decision,
)
from zrb.llm.engine.agent.run.openai_patch import (
    patch_openai_model_response_serialization,
)
from zrb.llm.engine.agent.run.output_salvage import reply_to_keep
from zrb.llm.engine.agent.run.partial_run import PartialRunAccumulator
from zrb.llm.engine.agent.run.prompt_content import (
    get_prompt_content as _get_prompt_content,
)
from zrb.llm.engine.agent.run.retry_loop import RetryState, handle_stream_error
from zrb.llm.engine.agent.run.round_budget import measure_round_budget
from zrb.llm.engine.agent.run.session_extension import (
    ExtensionState,
    apply_turn_end_extension,
    resolve_extended_return,
)
from zrb.llm.engine.agent.run.setup import (
    bind_contextvar,
    log_startup,
    resolve_context_dependencies,
    setup_print_and_events,
)
from zrb.llm.engine.agent.run.structured_output import (
    drop_rejected_output_calls,
    flatten_output_tool_calls,
)
from zrb.llm.engine.agent.run.turn_cursor import TurnCursor

if TYPE_CHECKING:
    from collections.abc import AsyncIterable

    from pydantic_ai import Agent, RunContext
    from pydantic_ai.agent import EventStreamHandler
    from pydantic_ai.messages import UserContent
    from pydantic_ai.models import Model

    from zrb.llm.capabilities.approval.any_approval_channel import AnyApprovalChannel
    from zrb.llm.capabilities.permission.policy import PermissionPolicy
    from zrb.llm.capabilities.sandbox.policy import SandboxPolicy
    from zrb.llm.engine.agent.run.typing_aliases import (
        CheckpointFn,
        History,
        PrintFn,
        PromptMessage,
        StreamEventHandler,
        UIEvent,
    )
    from zrb.llm.engine.agent.types import RunUsage
    from zrb.llm.presentation.ui.any_ui import AnyUI

    # What a run hands back: the model's output (typed by the agent's own
    # `output_type`, so unknowable here) and the history it produced.
    AgentRunOutput = tuple[Any, History]

# The OpenAI serialization patch is global and idempotent: apply it once per process.
_openai_patched = False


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


@dataclass
class _PreparedRequest:
    """One turn's history, and the sizes each stage measured on the way here.

    Carried between the four stages so none of them has to walk the history
    again to learn what the stage before it already knew. `tokens` is the
    history as it will be sent; `reserved_tokens` is what the system prompt
    costs; `message_tokens` is the user's own message.
    """

    history: History
    reserved_tokens: int = 0
    # Room the fit holds for the round-cost note, kept apart from what the system
    # prompt costs: the note is not part of the prompt a reader is shown, and
    # reporting its 64 tokens as prompt would misprice every resumed turn's
    # composition and round budget.
    note_reserve_tokens: int = 0
    before_tokens: int = 0
    before_messages: int = 0
    stage_tokens: int = 0
    stage_messages: int = 0
    tokens: int = 0
    message_tokens: int = 0
    has_processors: bool = False

    @property
    def fit_reserve_tokens(self) -> int:
        """What the window must keep clear: the prompt, and the note's room."""
        return self.reserved_tokens + self.note_reserve_tokens

    @property
    def composition(self) -> "ContextComposition":
        """Where this request's input went, as the counter measured it."""
        return ContextComposition(
            prompt_tokens=self.reserved_tokens,
            history_tokens=self.tokens,
            message_tokens=self.message_tokens,
        )


async def _prepare_history(
    agent: "Agent[None, Any]",
    message_history: History,
    prompt_content: PromptMessage,
    limiter: LLMLimiter,
    system_prompt: str,
    print_fn: PrintFn,
    effective_hook_manager: HookManager,
    typed_prompt: str = "",
) -> "_PreparedRequest":
    """Everything between the typed message and the request the model is handed.

    Four stages, one per reason to change: reserve what the system prompt costs,
    let the history processors compact it, fit what survived into the window, and
    measure the request the first round will send. The fit runs a second time
    after the POST_COMPACT hooks, because theirs is the one stage that can add to
    the history after it has been fitted. Nothing is paced here: the per-minute
    budget is spent per request, by `PacedModel` at the model boundary, so a
    turn's tool rounds are counted too. What this hands that wrapper is the
    first request's size, already counted.
    """
    prepared = _PreparedRequest(history=message_history)
    # Counted before the processors so the summarizer's threshold includes it.
    prepared.reserved_tokens = (
        limiter.count_tokens(system_prompt) if system_prompt else 0
    )
    # The round-cost note rides after this fit, so the fit holds room for the one
    # request that can carry a note and still be fitted: the first send of a turn
    # resumed past the threshold. Held apart from the system prompt above, which
    # is what the composition and the round budget report.
    prepared.note_reserve_tokens = _round_meter_reserve(
        message_history, prompt_content, agent
    )
    CFG.LOGGER.debug(f"System prompt reserved tokens: {prepared.reserved_tokens}")
    await _compact_history(
        prepared, agent, limiter, typed_prompt, effective_hook_manager
    )
    _fit_history_to_window(prepared, agent, limiter, prompt_content, print_fn)
    hook_context = await _announce_compaction(
        prepared, typed_prompt, effective_hook_manager
    )
    if hook_context:
        _fit_hook_context(
            prepared, agent, limiter, prompt_content, hook_context, print_fn
        )
    _measure_request(prepared, limiter, prompt_content)
    return prepared


async def _compact_history(
    prepared: "_PreparedRequest",
    agent: "Agent[None, Any]",
    limiter: LLMLimiter,
    typed_prompt: str,
    hook_manager: HookManager,
) -> None:
    """Run the history processors, and the PRE_COMPACT hooks around them."""
    history_processors = list(getattr(agent, "zrb_history_processors", None) or [])
    prepared.has_processors = bool(history_processors)
    prepared.before_tokens = limiter.count_tokens(prepared.history)
    prepared.before_messages = len(prepared.history)

    precompact_results = await hook_manager.execute_hooks(
        HookEvent.PRE_COMPACT,
        {
            "history": prepared.history,
            # The turn that caused this, as the user typed it. It joins the history
            # only after the event, so a hook recording what was asked has nowhere
            # else to read it from -- and `prompt_content` is not the same value:
            # a fallback model may have described an attachment into it.
            "prompt": typed_prompt,
            "token_count": prepared.before_tokens,
            "message_count": prepared.before_messages,
            "has_history_processors": prepared.has_processors,
        },
        trigger="auto",
    )
    precompact_context = extract_additional_context(precompact_results)
    if precompact_context:
        prepared.history = _prepend_system_context(prepared.history, precompact_context)

    # A blocking PreCompact skips summarization; the force-prune below still
    # runs, since an over-limit request cannot be sent regardless.
    precompact_block = extract_block_decision(precompact_results)
    if precompact_block.blocked:
        CFG.LOGGER.debug(
            f"PRE_COMPACT hook blocked compaction: {precompact_block.reason}"
        )
    else:
        for processor in history_processors:
            prepared.history = await processor(
                prepared.history, prepared.reserved_tokens
            )

    prepared.history = ensure_alternating_roles(prepared.history)
    # Taken after a PreCompact hook's context joins the history, which is not history
    # that was replaced: counting it as one would hide a dropped message behind it.
    prepared.stage_tokens = limiter.count_tokens(prepared.history)
    prepared.stage_messages = len(prepared.history)
    prepared.tokens = prepared.stage_tokens


def _fit_history_to_window(
    prepared: "_PreparedRequest",
    agent: "Agent[None, Any]",
    limiter: LLMLimiter,
    prompt_content: PromptMessage,
    print_fn: PrintFn,
) -> None:
    """Force-prune a history over the limit, then trim whole turns until it fits."""
    model = getattr(agent, "model", None)
    effective_limit = max(
        0, limiter.get_effective_context_window(model) - prepared.fit_reserve_tokens
    )
    # Before the event, so the counts describe the history that is sent. The post-compact
    # hook's own context is prepended after this, so the prune cannot drop it.
    if prepared.tokens > effective_limit:
        print_fn(
            f"\n[SYSTEM] History too large ({prepared.tokens} tokens) after summarization. Force pruning..."
        )
        safe_history: History = []
        if (
            prepared.history
            and limiter.count_tokens(prepared.history[-1]) < effective_limit
        ):
            safe_history = [prepared.history[-1]]
        prepared.history = safe_history
        prepared.tokens = limiter.count_tokens(prepared.history)

    fitted = limiter.fit_context_window(
        prepared.history, prompt_content, prepared.fit_reserve_tokens, model=model
    )
    if len(fitted) != len(prepared.history):
        prepared.history = fitted
        prepared.tokens = limiter.count_tokens(prepared.history)


async def _announce_compaction(
    prepared: "_PreparedRequest",
    typed_prompt: str,
    hook_manager: HookManager,
) -> str:
    """Tell the POST_COMPACT hooks what the fit kept, and take their context.

    Answers with the context a hook added, `""` when none did: that is the one
    addition the fit has already run past. It is deliberately *not* prepended
    here — the caller fits the history around its cost first, so that a trim
    cannot take the context apart along with the oldest turns.
    """
    postcompact_results = await hook_manager.execute_hooks(
        HookEvent.POST_COMPACT,
        {
            "history": prepared.history,
            "prompt": typed_prompt,
            "token_count": prepared.tokens,
            "message_count": len(prepared.history),
            # Both events fire on every turn, so a hook that records compactions has to
            # be told whether this turn replaced anything. These are the input to this
            # stage, and the counts above are what survived it.
            "before_token_count": prepared.stage_tokens,
            "before_message_count": prepared.stage_messages,
            # Fewer messages counts as a compaction even when the token total is not
            # smaller: a processor can replace many turns with one long one.
            "compacted": len(prepared.history) < prepared.stage_messages
            or prepared.tokens < prepared.stage_tokens,
            "has_history_processors": prepared.has_processors,
        },
        trigger="auto",
    )
    return extract_additional_context(postcompact_results) or ""


def _fit_hook_context(
    prepared: "_PreparedRequest",
    agent: "Agent[None, Any]",
    limiter: LLMLimiter,
    prompt_content: PromptMessage,
    context: str,
    print_fn: PrintFn,
) -> None:
    """Fit the history around a POST_COMPACT hook's context, never through it.

    The fit runs before the hooks, so their context is the one part of the request
    no fit has seen, and a hook that injects more than the fit left would put the
    request over the window -- which a provider refuses outright rather than trims.
    Fitting the combined history would trim whole turns off the front, and the
    context is the first of them: the hook's work would be silently gone. So its
    cost is reserved while the history is trimmed, and it is prepended afterwards,
    where no trim can reach it.
    """
    model = getattr(agent, "model", None)
    context_tokens = limiter.count_content_tokens(context)
    fitted = limiter.fit_context_window(
        prepared.history,
        prompt_content,
        prepared.fit_reserve_tokens + context_tokens,
        model=model,
    )
    if not fitted and not _can_send_context_alone(
        limiter, prompt_content, prepared.fit_reserve_tokens, context, model
    ):
        # Nothing survives beside the context and the context does not fit on its
        # own either. Saying so is the point: a request that cannot be sent helps
        # nobody, and neither does one that quietly lost what a hook injected.
        print_fn(
            f"\n[SYSTEM] POST_COMPACT hook context dropped: {context_tokens} tokens"
            " do not fit beside the prompt."
        )
        prepared.history = limiter.fit_context_window(
            prepared.history, prompt_content, prepared.fit_reserve_tokens, model=model
        )
        prepared.tokens = limiter.count_tokens(prepared.history)
        return
    prepared.history = _prepend_system_context(fitted, context)
    # The context's own tokens are added rather than measured off the combined
    # history: `count_tokens` prefers a provider usage anchor, which describes a
    # request that did not carry this context, so measuring would leave the
    # context uncounted for pacing and in `/usage`.
    prepared.tokens = limiter.count_tokens(fitted) + context_tokens


def _can_send_context_alone(
    limiter: LLMLimiter,
    prompt_content: PromptMessage,
    reserved_tokens: int,
    context: str,
    model: object,
) -> bool:
    """Whether a hook's context fits beside the new message with no history at all.

    Asked as a one-message history of its own, because `fit_context_window`
    returns an empty history unchanged: on a first turn there is nothing to trim,
    so an empty result says nothing about whether the context would have fitted.
    """
    probe = _prepend_system_context([], context)
    fitted = limiter.fit_context_window(
        probe, prompt_content, reserved_tokens, model=model
    )
    return bool(fitted)


def _measure_request(
    prepared: "_PreparedRequest",
    limiter: LLMLimiter,
    prompt_content: PromptMessage,
) -> None:
    """Count the message the turn's first request will carry.

    The pacing itself belongs to `PacedModel`, which spends one budget entry per
    request — a turn's tool rounds included — and is handed
    `prepared.tokens + prepared.message_tokens` for the first one. A request
    with no prompt text is measured as the history alone rather than skipped:
    it is still a request, so it is still paced.
    """
    if not prompt_content:
        return
    prepared.message_tokens = limiter.count_tokens(prompt_content)


def _paced_model(
    prepared: "_PreparedRequest",
    agent: "Agent[None, Any]",
    limiter: LLMLimiter,
    print_fn: Callable[..., object],
) -> "Model | None":
    """The run's model behind the round meter and `PacedModel`, or None.

    Every request this turn makes goes through both, the tool rounds included:
    the meter rides a note on the requests after the turn has proved long
    (`round_meter`), and the per-minute budget is spent per request rather than
    per turn. The meter is the outer wrapper, so the later requests are paced at
    the size they are sent at. The first request is credited with the size the
    fit measured, which is the history and the message — plus the room the fit
    held back for a note, because a resumed turn's first send carries one. An
    agent without a real model — a mock, or one still named by string — makes no
    request either could work on.
    """
    # lazy: heavy third-party
    from pydantic_ai.models import Model

    from zrb.llm.engine.agent.run.paced_model import PacedModel
    from zrb.llm.engine.agent.run.round_meter import RoundMeterModel

    model = getattr(agent, "model", None)
    if not isinstance(model, Model):
        return None
    return RoundMeterModel(
        PacedModel(
            model,
            limiter,
            print_fn,
            estimated_tokens=(
                prepared.tokens + prepared.message_tokens + prepared.note_reserve_tokens
            ),
        ),
        limiter,
        CFG.LLM_ROUND_METER_AFTER_REQUESTS,
    )


def _round_meter_reserve(
    history: History, prompt_content: PromptMessage, agent: "Agent[None, Any]"
) -> int:
    """Tokens the fit keeps back for the note this first request may carry."""
    # lazy: zrb internal (heavy via transitive)
    from zrb.llm.engine.agent.run.round_meter import reserve_note_tokens

    return reserve_note_tokens(
        history,
        prompt_content,
        getattr(agent, "model", None),
        CFG.LLM_ROUND_METER_AFTER_REQUESTS,
    )


def _prepend_system_context(history: History, content: str) -> History:
    """Return `history` with a system-prompt request carrying `content` in front."""
    # lazy: heavy third-party
    from pydantic_ai.messages import ModelRequest, SystemPromptPart

    return [ModelRequest(parts=[SystemPromptPart(content=content)]), *history]


async def _do_agent_run(
    agent: "Agent[None, Any]",
    cursor: TurnCursor,
    handler: "EventStreamHandler[None]",
    sandbox_deps: "SandboxPolicy | None",
    model: "Model | None" = None,
    send_history: History | None = None,
) -> Any:
    """Call `agent.run()` outside `_execution_loop`'s loop.

    Pyright workaround: inlined in the loop, `Agent.run`'s overloads are
    re-resolved on every narrowing pass.

    *model* is the paced wrapper the run spends its per-minute budget through;
    `None` leaves the agent's own model, which is what a mocked agent has.
    *send_history* overrides `cursor.history` only for the outbound provider
    request (for example, flattening undeclared `final_result` calls on a
    text-only turn without mutating the stored record).
    """
    # lazy: heavy third-party
    from pydantic_ai import UsageLimits

    return await agent.run(
        cursor.message,
        message_history=cursor.history if send_history is None else send_history,
        deferred_tool_results=cursor.results,
        usage_limits=UsageLimits(request_limit=_request_limit()),
        event_stream_handler=handler,
        model=model,
        # deps_type is pinned to None (see create_agent); `sandbox_gate` reads
        # `ctx.deps` regardless.
        deps=cast(Any, sandbox_deps),
    )


async def _execution_loop(
    agent: "Agent[None, Any]",
    current_message: PromptMessage,
    current_history: History,
    print_fn: PrintFn,
    effective_event_handler: StreamEventHandler | None,
    effective_tool_confirmation: AnyToolConfirmation,
    effective_ui: AnyUI | None,
    effective_hook_manager: HookManager,
    effective_approval_channel: "AnyApprovalChannel | None",
    checkpoint_fn: CheckpointFn | None = None,
    sandbox_deps: "SandboxPolicy | None" = None,
    nested_run: bool = False,
    composition: "ContextComposition | None" = None,
    system_tokens: int = 0,
    model: "Model | None" = None,
    initial_accumulated: Sequence[object] = (),
) -> AgentRunOutput:
    # lazy: heavy third-party
    from pydantic_ai import DeferredToolRequests

    cursor = TurnCursor(
        history=current_history,
        message=current_message,
        run_history=current_history,
        accumulated=list(cast("History", initial_accumulated)),
        composition=composition,
    )
    retry_state = RetryState()
    extension_state = ExtensionState()
    partial_run = PartialRunAccumulator()
    checkpoint_writer = create_checkpoint_writer(checkpoint_fn)

    try:
        # What opened the next round. The turn opens on the prepared request;
        # every round after it opens on whatever sent the loop back — a failed
        # stream, an approval that arrived, or an extension that kept the turn
        # going — and says so on the request rows it writes.
        reason = REASON_OPENING
        while True:
            cursor.begin_round(
                sanitize_history(
                    cursor.history,
                    allow_orphaned_tool_calls=(cursor.results is not None),
                )
            )
            cursor.budget = measure_round_budget(
                cursor.history,
                get_run_llm_limiter(),
                requests_before=cursor.requests,
                trigger_tokens=CFG.LLM_CONVERSATIONAL_SUMMARIZATION_TOKEN_THRESHOLD,
                system_tokens=system_tokens,
                message_window=CFG.LLM_HISTORY_SUMMARIZATION_WINDOW,
                # The history processors ran before this turn's first round and
                # will not run again inside it, so a round that resumes approved
                # calls is the one boundary where a rewrite would be wrong.
                is_result_pending=cursor.results is not None,
                gap_seconds=(
                    None
                    if cursor.last_round_at is None
                    else time.monotonic() - cursor.last_round_at
                ),
            )
            stream_error = await _stream_one_round(
                agent,
                cursor,
                partial_run,
                effective_ui,
                effective_event_handler,
                checkpoint_writer,
                sandbox_deps,
                reason=reason,
                model=model,
            )
            cursor.last_round_at = time.monotonic()

            if stream_error is not None:
                await _recover_from_stream_error(
                    stream_error,
                    retry_state,
                    cursor,
                    partial_run,
                    print_fn,
                    effective_hook_manager,
                )
                reason = REASON_RETRY
                continue

            if isinstance(cursor.output, DeferredToolRequests):
                if not await _resolve_deferred_requests(
                    cursor,
                    effective_tool_confirmation,
                    effective_ui,
                    effective_hook_manager,
                    effective_approval_channel,
                ):
                    # Approval pending out-of-band: the turn suspends (no
                    # STOP/SESSION_END) and resumes when the approval arrives.
                    return cursor.output, cursor.run_history
                reason = REASON_RESUME
                continue

            # Weak or overloaded providers sometimes return no text and no
            # tool call; regenerate a bounded number of times.
            if _is_empty_turn_output(cursor):
                _retry_empty_completion(retry_state, cursor, print_fn)
                reason = REASON_RETRY
                continue

            cursor.commit_round()
            finished = await _finish_turn(
                cursor, extension_state, effective_hook_manager, print_fn, nested_run
            )
            if finished is not None:
                return finished
            reason = REASON_CONTINUE
    except asyncio.CancelledError as ce:
        partial_run.is_interrupted = True
        setattr(ce, "zrb_partial_run", partial_run)
        raise
    except Exception as raised:
        e = add_credential_hint(raised)
        if e is not raised and hasattr(raised, "zrb_history"):
            setattr(e, "zrb_history", getattr(raised, "zrb_history"))
        partial_run.error = str(e)
        setattr(e, "zrb_partial_run", partial_run)
        if not hasattr(e, "zrb_history"):
            setattr(
                e,
                "zrb_history",
                _resolve_crash_history(partial_run, cursor.run_history),
            )
        raise e
    finally:
        # Drained here so a lagging write cannot land after the caller's
        # end-of-turn save.
        await drain_checkpoints(checkpoint_writer)


async def _stream_one_round(
    agent: "Agent[None, Any]",
    cursor: TurnCursor,
    partial_run: PartialRunAccumulator,
    effective_ui: AnyUI | None,
    effective_event_handler: StreamEventHandler | None,
    checkpoint_writer: "CheckpointWriter | None",
    sandbox_deps: "SandboxPolicy | None",
    *,
    reason: str,
    model: "Model | None" = None,
) -> Exception | None:
    """Run the agent once, recording its output on `cursor`.

    *reason* says what opened this round, and is filed on the request rows the
    round writes — the opening of a turn, a retry, a resume, or an extension
    keeping the turn going.

    Returns the exception the stream raised, for the caller's retry decision,
    or `None` when the round produced a result.
    """
    # lazy: heavy third-party
    from pydantic_ai import AgentRunResultEvent, DeferredToolRequests

    send_history, unflatten_prefix = _prepare_send_history(agent, cursor.history)
    handler = _build_event_stream_handler(
        effective_ui,
        effective_event_handler,
        partial_run,
        checkpoint_writer=checkpoint_writer,
        baseline_len=len(send_history),
        unflatten_prefix=unflatten_prefix,
    )
    started_at = time.monotonic()
    cursor.spoken = None
    cursor.emotion = ""
    cursor.spoken_from_body = False
    cursor.answer = ""
    try:
        # Docs: https://ai.pydantic.dev/agents/#streaming-all-events
        CFG.LOGGER.debug(f"Run started, current_results={cursor.results}")
        result = await _do_agent_run(
            agent, cursor, handler, sandbox_deps, model, send_history=send_history
        )
        cursor.output = result.output
        history = _restore_unflattened_history(result.all_messages(), unflatten_prefix)
        # A structured voice reply arrives as the output tool's call and its
        # return. The record keeps that exchange as the model produced it — the
        # call is the reply — while the turn renders it for the screen and
        # carries the call itself for everything that is not the screen.
        if isinstance(cursor.output, SpokenReply):
            reply = cursor.output
            cursor.output = render_spoken_reply(reply)
            cursor.answer = describe_output_call(reply.model_dump())
            cursor.spoken = reply.spoken.strip()
            cursor.emotion = reply.emotion
            current_reply_emotion.set(reply.emotion)
        elif (
            isinstance(cursor.output, str)
            and cursor.output.strip()
            and _has_spoken_reply_output(agent)
        ):
            # A voice turn that answered in prose. Text is a legal output beside
            # the shape, so this is the reply, not a draft the run rejected. It
            # names no line for the ear, so the ear gets its opening — the
            # fallback a reply without a block has always had — rather than the
            # silence an empty `spoken` would be, and the warning below is how
            # the miss stays visible instead of passing as a deliberate silence.
            #
            # A blank text is not a reply and is not handled here: left alone it
            # reaches the loop's empty-completion retry below, which regenerates
            # it a bounded number of times and then fails the turn naming the
            # provider. Raising inside the round would leave as a stream error
            # instead, past that recovery.
            reply = reply_from_body(cursor.output)
            cursor.output = render_spoken_reply(reply)
            # The line is spoken and not recorded: written on the record, the
            # renderer would quote it above the body it was cut from.
            spoken_line = spoken_line_from_body(reply.body)
            # No paragraph of it is prose — a reply that is all table or code.
            # `None` is "no voice fields", which sends the hook down the path
            # every reply without a line has taken: read, or repaired into one.
            cursor.spoken = spoken_line or None
            cursor.emotion = ""
            cursor.spoken_from_body = True
            current_reply_emotion.set("")
            read = (
                f"its opening ({len(spoken_line)} characters) is read in place "
                "of a spoken line"
                if spoken_line
                else "no paragraph of it is prose, so the reply is read whole"
            )
            CFG.LOGGER.warning(
                f"A voice turn answered in prose; the reply is shown and {read}."
            )
        CFG.LOGGER.debug(f"Got result, result_output type: {type(cursor.output)}")
        cursor.run_history = sanitize_history(
            drop_rejected_output_calls(history),
            allow_orphaned_tool_calls=isinstance(cursor.output, DeferredToolRequests),
        )
        _record_run_usage(
            result.response.model_name,
            result.usage,
            effective_ui,
            started_at,
            result.new_messages(),
            # Taken, not read: only the round that sends the prepared request
            # describes it, and this is that round the first time round.
            composition=cursor.take_composition(),
            turn=cursor.turn_id,
            budget=cursor.take_budget(),
            pending_call_ids=_pending_tool_call_ids(cursor.output),
        )
        # After the sum, so a reader who has the turn's line can find the
        # requests that made it. The round's own messages are what it sent.
        record_round_requests(cursor, result.new_messages(), reason)
        if effective_event_handler:
            await effective_event_handler(AgentRunResultEvent(result=result))
        return None
    except Exception as stream_exc:
        kept = reply_to_keep(stream_exc, partial_run.latest_history)
        if kept:
            # The model never took the shape the turn asked for. Keep what it
            # wrote, and leave the voice empty: planning written while failing
            # to answer is not what the listener asked to hear.
            CFG.LOGGER.warning(
                "The model never answered in the expected shape; keeping the "
                f"{len(kept)} characters it wrote instead of failing the turn."
            )
            cursor.output = kept
            cursor.spoken = ""
            cursor.emotion = ""
            cursor.run_history = sanitize_history(partial_run.latest_history or [])
            return None
        return _explain_usage_limit(stream_exc)
    finally:
        _set_active_run_context(effective_ui, None)


def _output_type_members(agent: "Agent[None, Any]") -> tuple[object, ...]:
    """The concrete member types declared on *agent*'s `output_type`."""
    output_type = getattr(agent, "output_type", None)
    if output_type is None:
        return ()
    if isinstance(output_type, (list, tuple)):
        return tuple(output_type)
    members = getattr(output_type, "__args__", None)
    if isinstance(members, tuple):
        return members
    return (output_type,)


def _has_spoken_reply_output(agent: "Agent[None, Any]") -> bool:
    """Whether the turn may answer with `SpokenReply`, alone or beside text.

    A voice turn's output spec is `SpokenReply | str`, so a prose reply is a
    legal answer and not a rejected draft. A text turn's is `str` alone, where
    a string is simply the answer and nothing about it is a voice reply.
    """
    return any(member is SpokenReply for member in _output_type_members(agent))


def _is_text_only_output(agent: "Agent[None, Any]") -> bool:
    """Whether *agent* declares no structured output tool (`str`, alone or with
    `DeferredToolRequests`).

    When speech is switched off mid-session, or a delegated task inherits a
    parent's voice history, the next request does not offer `final_result` as a
    tool. Only an explicit text-only `output_type` answers True, so a mocked
    agent without a configured `output_type` is left untouched.
    """
    # lazy: heavy third-party
    from pydantic_ai import DeferredToolRequests

    members = _output_type_members(agent)
    return bool(members) and all(
        member in (str, DeferredToolRequests) for member in members
    )


def _prepare_send_history(
    agent: "Agent[None, Any]", history: History
) -> tuple[History, tuple[History, int] | None]:
    """Build the send-only history for *agent*, plus a restore handle if flattened.

    Keeping flattening send-only preserves stored `final_result` exchanges when
    speech is toggled off for a single turn and switched back on later.
    """
    if not _is_text_only_output(agent):
        return history, None
    flattened = flatten_output_tool_calls(history)
    if flattened == history:
        return history, None
    return flattened, (list(history), len(flattened))


def _restore_unflattened_history(
    messages: History,
    unflatten_prefix: tuple[History, int] | None,
) -> History:
    """Re-attach the unflattened prefix ahead of messages produced by a text run."""
    if unflatten_prefix is None or not isinstance(messages, list):
        return messages
    stored_prefix, flattened_len = unflatten_prefix
    return [*stored_prefix, *messages[flattened_len:]]


def _prepare_opening_turn(
    agent: "Agent[None, Any]",
    history: History,
    prompt_content: PromptMessage,
) -> tuple[History, PromptMessage, History]:
    """Merge same-role prompts and return any prompt folded into `history[-1]`
    so `TurnCursor.accumulated` keeps it."""
    current_history = history
    tail_parts_before_merge = (
        len(getattr(current_history[-1], "parts", None) or ()) if current_history else 0
    )
    current_message = merge_consecutive_messages(current_history, prompt_content)
    merged_opening = _extract_merged_opening(
        current_history,
        tail_parts_before_merge,
        was_merged=(prompt_content is not None and current_message is None),
    )
    return current_history, current_message, merged_opening


def _is_empty_turn_output(cursor: TurnCursor) -> bool:
    """Whether *cursor* produced a blank prose completion worth regenerating.

    A structured `final_result` call sets `cursor.answer`, so an explicit empty
    voice reply is accepted rather than retried as a blank provider completion.
    """
    return not cursor.answer and is_empty_completion(cursor.output)


def _extract_merged_opening(
    history: History,
    prior_tail_parts: int,
    *,
    was_merged: bool,
) -> History:
    """The turn's opening prompt when `merge_consecutive_messages` folded it into `history[-1]`.

    A voice turn ends with a `ModelRequest` carrying the `final_result`
    acknowledgement, so the next turn's `UserPromptPart` is appended to that
    request rather than placed in a new message. Seeding `TurnCursor.accumulated`
    with the appended part keeps Stop hooks (`finish-nudge`, `memory-reviewer`)
    seeing what the user asked on Turn 2 and beyond.
    """
    if not was_merged or not history:
        return []
    tail = history[-1]
    parts = getattr(tail, "parts", None)
    if (
        not isinstance(parts, (list, tuple))
        or len(parts) <= prior_tail_parts
        or not is_dataclass(tail)
    ):
        return []
    return [replace(tail, parts=list(parts[prior_tail_parts:]))]


def _record_run_usage(
    model_name: str,
    usage: "RunUsage",
    effective_ui: "AnyUI | None",
    started_at: float,
    new_messages: History | None = None,
    composition: "ContextComposition | None" = None,
    turn: str = "",
    budget: "RoundBudget | None" = None,
    pending_call_ids: Collection[str] = (),
) -> None:
    """Write one usage-log line for the round that just finished.

    *new_messages* are this round's own messages, where each tool call and its
    result already sit, so the per-tool counts cost one pass at the end of the
    round instead of a hook on every call. The call that carries the answer is
    `OUTPUT_TOOL_NAME`, not a tool the model reached for, and is left out.

    *composition* is where this request's input went. Only the round that sends
    the prepared request has one; the others omit it rather than repeat it.

    *turn* is the id every round of one turn shares, so the per-request rows
    written underneath this line can be read against the sum it carries.

    *budget* is what the compaction trigger would have seen at this round's
    boundary (`round_budget`). It is written and not acted on: a rule that
    re-checks the trigger inside a running turn has to be decided on these rows.

    *pending_call_ids* are the calls this round left waiting on purpose, so the
    counter does not report them as failures: an approval the user has yet to
    give, a call deferred to another process. Every other call without a result
    is one — a name that does not exist, above all, which the provider answers
    with no tool return at all.

    The session name is the UI's, because that is where a conversation's
    identity lives; a headless run records an empty one and `/usage` still sees
    its tokens in the day and week windows.
    """
    session = ""
    if effective_ui is not None:
        session = effective_ui.session.conversation_session_name or ""
    measured = isinstance(new_messages, list)
    calls, errors = count_tool_calls(
        new_messages if measured else [],
        output_tool_name=OUTPUT_TOOL_NAME,
        pending_call_ids=pending_call_ids,
    )
    record_usage(
        usage,
        model=model_name if isinstance(model_name, str) else "",
        session=session,
        duration_ms=get_elapsed_ms(started_at),
        # None, not {}, when the messages were not measurable: no per-tool
        # detail means "unknown", and the provider's own count is what is left.
        tool_counts=calls if measured else None,
        tool_errors=errors,
        context=composition,
        turn=turn,
        budget=budget,
    )


def _pending_tool_call_ids(output: object) -> set[str]:
    """The calls this round left waiting, by id.

    A deferred `output` is a round that stopped on purpose: the model asked for
    tools this run hands to someone else, or for calls a person has yet to
    approve. Those calls carry no tool return, and the counter would otherwise
    read that silence as a failure. Anything else — a plain answer, a text
    reply — leaves no call waiting.
    """
    # lazy: heavy third-party — a deferred output is rare, and the type is only
    # needed where it can appear.
    from pydantic_ai import DeferredToolRequests

    if not isinstance(output, DeferredToolRequests):
        return set()
    waiting: list[object] = []
    for field_name in ("calls", "approvals"):
        parts = getattr(output, field_name, ())
        # A test double standing in for the output carries neither as a list;
        # nothing is waiting there, and nothing may be read out of a mock.
        if isinstance(parts, (list, tuple)):
            waiting.extend(parts)
    waiting_ids: set[str] = set()
    for part in waiting:
        call_id = getattr(part, "tool_call_id", "")
        if isinstance(call_id, str) and call_id:
            waiting_ids.add(call_id)
    return waiting_ids


async def _recover_from_stream_error(
    stream_error: Exception,
    retry_state: RetryState,
    cursor: TurnCursor,
    partial_run: PartialRunAccumulator,
    print_fn: PrintFn,
    effective_hook_manager: HookManager,
) -> None:
    """Prepare `cursor` for a retry, or raise when the error is unrecoverable."""
    # Read before the commit below clears the results: the committed turn
    # holds the approved tool's return and must stay unprunable.
    min_turns = cursor.prune_floor
    _commit_executed_deferred_results(cursor, partial_run)
    outcome = await handle_stream_error(
        retry_state,
        stream_error,
        cursor.history,
        cursor.message,
        cursor.run_history,
        print_fn,
        min_turns=min_turns,
    )
    if not outcome.should_retry:
        # Observe-only; guarded so a hook cannot mask the original exception.
        try:
            await effective_hook_manager.execute_hooks(
                HookEvent.STOP_FAILURE,
                {"error": str(stream_error), "history": cursor.run_history},
                error=str(stream_error),
                error_type=classify_error_type(stream_error),
            )
        except Exception:
            CFG.LOGGER.debug("StopFailure hook raised", exc_info=True)
        raise stream_error
    cursor.history = outcome.new_history or cursor.history
    cursor.message = outcome.new_message
    if outcome.clear_results:
        cursor.results = None


def _commit_executed_deferred_results(
    cursor: TurnCursor, partial_run: PartialRunAccumulator
) -> None:
    """Commit a resumed round through its tool returns and drop the results.

    pydantic-ai runs approved tools before the model call that failed, so
    resending the results would run them again.
    """
    if cursor.results is None or partial_run.latest_history is None:
        return
    executed = history_through_deferred_returns(
        partial_run.latest_history, cursor.results
    )
    if executed is None:
        return
    cursor.run_history = executed
    cursor.commit_round()
    cursor.carry_forward()
    cursor.results = None


async def _resolve_deferred_requests(
    cursor: TurnCursor,
    effective_tool_confirmation: AnyToolConfirmation,
    effective_ui: AnyUI | None,
    effective_hook_manager: HookManager,
    effective_approval_channel: "AnyApprovalChannel | None",
) -> bool:
    """Run the turn's deferred tool calls and set up the next round.

    Returns False when approval is pending out-of-band, which suspends the
    turn rather than ending it.
    """
    # Before `carry_forward` makes this tool call look like prior history.
    cursor.commit_round()
    CFG.LOGGER.debug("Got DeferredToolRequests, calling process_deferred_requests")
    # Past the setup guards the UI is always resolved.
    if effective_ui is None:
        raise RuntimeError(
            "a deferred tool call reached the resolver with no UI to ask through"
        )
    cursor.results = await process_deferred_requests(
        cursor.output,
        effective_tool_confirmation,
        effective_ui,
        effective_hook_manager,
        effective_approval_channel,
    )
    CFG.LOGGER.debug(f"process_deferred_requests returned: {cursor.results}")
    if cursor.results is None:
        return False

    cursor.results = rebuild_for_denials(cursor.results)
    cursor.message = None
    # Every resolved call has an approval entry, so run_history feeds the next
    # iteration as-is; history processors already ran in _prepare_history.
    cursor.carry_forward()
    CFG.LOGGER.debug("Continuing to next iteration with current_results")
    return True


def _retry_empty_completion(
    retry_state: RetryState, cursor: TurnCursor, print_fn: PrintFn
) -> None:
    """Drop the empty turn so the next round regenerates it, or give up."""
    if (
        retry_state.empty_completion_retry_count
        >= retry_state.max_empty_completion_retries
    ):
        raise RuntimeError(
            "Model returned an empty response "
            f"{retry_state.empty_completion_retry_count + 1} times. The "
            "provider may be overloaded, or the conversation may exceed "
            "the model's context window."
        )
    retry_state.empty_completion_retry_count += 1
    print_fn(
        "\n[SYSTEM] Model returned an empty response — retrying "
        f"(attempt {retry_state.empty_completion_retry_count}/"
        f"{retry_state.max_empty_completion_retries})..."
    )
    CFG.LOGGER.debug(
        f"Empty completion (output={cursor.output!r}); "
        "dropping the empty turn and regenerating"
    )
    cursor.run_history = history_without_trailing_response(cursor.run_history)
    cursor.commit_round()
    cursor.carry_forward()
    cursor.message = None
    cursor.results = None
    cursor.output = None


def is_memory_due_for_turn() -> bool:
    """Whether a completed turn owes the memory log a line.

    Due on every completed turn while memory is on, whether or not the reviewer
    is: the line is written by a log-only hook, and switching off the per-turn
    small-model call must not also stop recording what the day held. The reviewer
    reads the same flag, and its own switch decides whether it joins.
    """
    return bool(CFG.LLM_MEMORY_ENABLED)


_HOOK_BADGE_KEY_PREFIX = "hook:"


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


def _present_answer(
    cursor: TurnCursor, nested_run: bool, extension_state: ExtensionState
) -> None:
    """Draw the turn's answer now, before its Stop hooks read it.

    The presenter is bound by the UI running the turn (`turn_execution.py`),
    so an engine run with no surface — a CLI one-shot, a test — draws nothing.
    A nested run draws nothing either: its answer belongs to the delegating
    tool, which decides what the surface sees.

    A continuation a non-replacing extension asked for is not the answer: the
    extension froze the earlier output and `resolve_extended_return` will
    return it. Presenting the continuation would leave its acknowledgement as
    the last thing drawn and as `last_output`. A blocking or replacing
    extension does return the continuation, so that one is presented.
    """
    if nested_run:
        return
    if extension_state.answer_captured and not extension_state.return_extended:
        return
    presenter = current_answer_presenter.get()
    if presenter is None:
        return
    answer = cursor.output
    if isinstance(answer, str) and answer.strip():
        presenter(answer)


async def _finish_turn(
    cursor: TurnCursor,
    extension_state: ExtensionState,
    effective_hook_manager: HookManager,
    print_fn: PrintFn,
    nested_run: bool = False,
) -> AgentRunOutput | None:
    """Fire STOP and settle the turn, or set up the round a hook asked for.

    A blocking STOP hook re-runs the agent with its reason; a systemMessage
    hook runs one more turn. Manual interrupts never reach here (the TUI fires
    its own Stop). Returns `(output, history)`, or `None` for another round.
    """
    wrote_files = turn_wrote_files(cursor.accumulated)
    # Before the hooks, not after: they run inside the run, so the caller's
    # append happens only once every one of them has finished. A Stop judge
    # reading the turn for forty seconds otherwise holds the answer off the
    # screen for forty seconds, with the voice already finished.
    _present_answer(cursor, nested_run, extension_state)
    stop_results = await effective_hook_manager.execute_hooks(
        HookEvent.STOP,
        {
            # The answer as a reader that is not the screen gets it: a structured
            # reply is the `final_result` call it was sent as, a text turn its
            # text. The rendered quote and rule belong to the screen alone.
            "output": cursor.answer or cursor.output,
            # The voice turn's fields: the Stop speech hook reads these instead
            # of parsing a marker. Both are absent on a plain text turn.
            "spoken": cursor.spoken,
            "emotion": cursor.emotion,
            "spoken_from_body": cursor.spoken_from_body,
            "history": cursor.run_history,
            "turn": cursor.accumulated,
            "wrote_files": wrote_files,
            "changed_paths": turn_changed_paths(cursor.accumulated),
            "run_scope": get_current_agent_run_scope(),
            "turn_id": cursor.turn_id,
            "turn_started_at": cursor.started_at.isoformat(),
            # Read here, where the turn ends, rather than by whoever reads the payload:
            # the memory reviewer's hook is asynchronous, so a Stop at 23:59 can be
            # reviewed at 00:01 and a date taken then files the turn under the next day.
            "turn_ended_at": datetime.now().astimezone().isoformat(),
            "nested_run": nested_run,
            "memory_due": is_memory_due_for_turn(),
        },
        stop_hook_active=extension_state.block_count > 0,
        last_assistant_message=(
            cursor.output if isinstance(cursor.output, str) else None
        ),
    )
    stop_outcome = apply_turn_end_extension(
        stop_results,
        extension_state,
        cursor.output,
        cursor.run_history,
        print_fn,
    )
    if stop_outcome.should_continue:
        cursor.message = stop_outcome.new_message
        cursor.history = stop_outcome.new_history or cursor.history
        cursor.output = None
        cursor.results = None
        return None
    return resolve_extended_return(extension_state, cursor.output, cursor.run_history)


def _resolve_crash_history(
    partial_run: PartialRunAccumulator, run_history: History
) -> History:
    """The best history to attach to an unhandled run exception.

    `run_history` only updates when `agent.run()` returns; the live
    `ctx.messages` covers the whole turn, dangling tool call included (the
    caller closes it via `close_dangling_tool_calls`).
    """
    if partial_run.latest_history is not None:
        return list(partial_run.latest_history)
    return run_history


def _build_event_stream_handler(
    effective_ui: AnyUI | None,
    effective_event_handler: StreamEventHandler | None,
    partial_run: PartialRunAccumulator,
    checkpoint_writer: CheckpointWriter | None = None,
    baseline_len: int = 0,
    unflatten_prefix: tuple[History, int] | None = None,
) -> "EventStreamHandler[None]":
    """Build the `event_stream_handler` for one `agent.run()` call.

    Registers the live `RunContext` on the UI so a mid-turn message can be
    steered into this run; the caller clears it after `agent.run()`.
    `checkpoint_writer` is offered a snapshot whenever `ctx.messages` grows and
    ends in a `ModelRequest` — a structurally complete history.
    """
    last_checkpoint_len = baseline_len

    async def _handler(
        ctx: "RunContext[None]", events: AsyncIterable["UIEvent"]
    ) -> None:
        nonlocal last_checkpoint_len
        _set_active_run_context(effective_ui, ctx)
        async for event in events:
            partial_run.record_event(event)
            # Live reference for the crash/cancel fallback in `_execution_loop`.
            partial_run.latest_history = _restore_unflattened_history(
                ctx.messages, unflatten_prefix
            )
            if effective_event_handler:
                await effective_event_handler(event)
            if _is_checkpoint_boundary(ctx.messages, last_checkpoint_len):
                last_checkpoint_len = len(ctx.messages)
                # A structurally complete history: the moment a message held in
                # the queue can join this turn and be read by its next request
                # (ADR-0078).
                _deliver_queued_messages(effective_ui)
                if checkpoint_writer is not None:
                    # Copy now: the source list keeps growing.
                    checkpoint_writer.submit(
                        list(
                            _restore_unflattened_history(ctx.messages, unflatten_prefix)
                        )
                    )

    return _handler


def _is_checkpoint_boundary(messages: History, last_checkpoint_len: int) -> bool:
    # lazy: heavy third-party
    from pydantic_ai.messages import ModelRequest

    return len(messages) > last_checkpoint_len and isinstance(
        messages[-1], ModelRequest
    )


def _deliver_queued_messages(effective_ui: AnyUI | None) -> None:
    """Hand the ready queued messages to this run, on a checkpoint boundary.

    A message typed while a turn runs joins that turn here instead of waiting
    for it to end: the history is complete, so the request being assembled reads
    it. Only entries the queue calls ready go — not the one the user is editing,
    and none inside its grace window — and nothing is interrupted, since the
    model is asking again anyway. A UI that cannot deliver (a custom one, or one
    with no queue) reports that nothing moved.

    Nothing is caught here: delivering is queue bookkeeping plus a UI's echo
    redraw, and each of those guards its own failure — swallowing a new class of
    error to keep the turn alive would hide the reason it was thrown.
    """
    if effective_ui is not None:
        effective_ui.input.deliver_queued_messages_early()


def _set_active_run_context(
    effective_ui: AnyUI | None, ctx: "RunContext[None] | None"
) -> None:
    """Best-effort: not every `AnyUI` implementer supports steering.

    The run's cut signal is published beside it, and both are read through the
    same UI the keybinding handler already has — the handler runs in the UI's
    task, where the run's context variables are not visible.
    """
    if effective_ui is None:
        return
    signal = get_run_shell_cut_signal() if ctx is not None else None
    for name, value in (("active_run_context", ctx), ("shell_cut_signal", signal)):
        try:
            setattr(effective_ui, name, value)
        except AttributeError:
            pass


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


def _request_limit() -> int | None:
    """The per-run model-request cap, or ``None`` when disabled."""
    limit = CFG.LLM_MAX_REQUEST_PER_RUN
    return limit if limit > 0 else None


def _explain_usage_limit(exc: Exception) -> Exception:
    """Turn pydantic-ai's request-limit error into an actionable halt.

    A ``RuntimeError`` is not retryable in ``handle_stream_error``, so the run
    halts instead of re-hitting the cap.
    """
    # lazy: heavy third-party
    from pydantic_ai.exceptions import UsageLimitExceeded

    if not isinstance(exc, UsageLimitExceeded):
        return exc
    return RuntimeError(
        f"Stopped after {CFG.LLM_MAX_REQUEST_PER_RUN} model requests in one run "
        f"({CFG.ENV_PREFIX}_LLM_MAX_REQUEST_PER_RUN). This cap exists to catch a "
        "run that is repeating itself rather than progressing — check the work "
        "done so far before raising it, since a higher cap on a loop that is not "
        "converging only spends more tokens. Set it to 0 to disable."
    )


async def _apply_multimodal_fallback(
    prompt_content: PromptMessage,
    agent: "Agent[None, Any]",
    print_fn: PrintFn,
) -> PromptMessage:
    """Replace binaries the main model can't consume with text descriptions.

    Uses the multimodal model when configured; otherwise unsupported
    attachments are dropped with a warning.
    """
    # lazy: transitively heavy — multimodal_describe loads pydantic_ai, pdfplumber, prompt_toolkit
    from zrb.llm.capabilities.tool.multimodal_describe import (
        replace_unsupported_attachments,
    )

    main_model = getattr(agent, "model", None)
    return await replace_unsupported_attachments(
        cast("str | list[UserContent] | None", prompt_content),
        main_model=main_model,
        multimodal_model=resolve_configured_multimodal_model(),
        print_fn=print_fn,
    )
