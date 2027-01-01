"""Single-turn execution helpers for `LLMTask`: summarization, agent assembly, and run loop."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from contextlib import nullcontext
from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

from zrb.config.config import CFG
from zrb.llm.capabilities.permission import PermissionPolicyInput, resolve_policy
from zrb.llm.capabilities.prompt.live_context.context import previous_git_baseline
from zrb.llm.capabilities.sandbox import (
    SandboxInput,
    SandboxPolicy,
    coerce_sandbox,
    get_effective_sandbox_policy,
    pinned_shell_containment,
    resolve_session_containment_state,
    sandbox_policy,
)
from zrb.llm.contracts.config.model_resolver import apply_model_hooks
from zrb.llm.contracts.shared.agent_state import (
    get_current_ui,
    override_run_scope,
    pending_turn_id,
)
from zrb.llm.contracts.shared.ambient_state import get_session_ownership_key
from zrb.llm.contracts.shared.usage_log import CompactionDetail
from zrb.llm.contracts.util.attachment import get_attachments
from zrb.llm.contracts.util.spoken_reply import voice_output_type
from zrb.llm.engine.summarizer import warn_forced_compaction
from zrb.llm.orchestration.task.shared_getters import resolve_skip_approval
from zrb.llm.presentation.ui.fallback.resolution import resolve_ui
from zrb.util.attr import get_attr, get_bool_attr
from zrb.util.contextvar_scope import scoped

if TYPE_CHECKING:
    from zrb.attr.type import BoolAttr, StrAttr
    from zrb.context.any_context import AnyContext
    from zrb.llm.capabilities.approval.any_approval_channel import AnyApprovalChannel
    from zrb.llm.capabilities.history_manager.any_history_manager import (
        AnyHistoryManager,
    )
    from zrb.llm.capabilities.hook.manager import HookManager
    from zrb.llm.contracts.config.limiter import LLMLimiter
    from zrb.llm.contracts.config.model_resolver import ModelHook
    from zrb.llm.contracts.shared.stream_observer import StreamObserver
    from zrb.llm.contracts.types import (
        AbstractCapability,
        AbstractToolset,
        ModelMessage,
        UserContent,
    )
    from zrb.llm.engine.agent.common import HistoryProcessor
    from zrb.llm.engine.agent.run.runner import AnyToolConfirmation
    from zrb.llm.orchestration.task.llm_task import LLMTask
    from zrb.llm.presentation.ui.any_ui import AnyUI


@dataclass(frozen=True)
class LLMExecutionConfig:
    """Per-turn settings passed from `LLMTask` into execution helpers."""

    message: StrAttr | None
    attachment: (
        UserContent
        | list[UserContent]
        | Callable[[AnyContext], UserContent | list[UserContent] | None]
        | None
    )
    summarize_commands: list[str]
    uis: list[AnyUI]
    yolo: BoolAttr
    dynamic_yolo: Callable[..., bool] | None
    permissions: PermissionPolicyInput
    sandbox: SandboxInput | BoolAttr
    llm_limiter: LLMLimiter
    tool_confirmation: AnyToolConfirmation
    hook_manager: HookManager | None
    approval_channel: AnyApprovalChannel | None
    stream_observers: list[StreamObserver]
    history_processors: list[HistoryProcessor]
    capabilities: list[AbstractCapability[None]]
    model_getter: ModelHook | None
    model_renderer: ModelHook | None


async def execute_llm_task_turn(
    task: LLMTask,
    ctx: AnyContext,
    config: LLMExecutionConfig,
    *,
    toolsets: list[AbstractToolset[None]] | None,
    create_agent_fn: Callable[..., object],
    run_agent_fn: Callable[..., Awaitable[tuple[object, list[ModelMessage]]]],
    summarize_history_fn: Callable[..., Awaitable[list[ModelMessage]]],
) -> object:
    """Load history, handle `/compress`, run the agent turn, and persist results."""
    conversation_name = task.get_conversation_name(ctx)
    history_manager = task.get_history_manager(ctx)
    message_history = await asyncio.to_thread(history_manager.load, conversation_name)
    user_message = cast(str, get_attr(ctx, config.message, ""))
    user_attachments = get_attachments(ctx, config.attachment)

    # One id for the whole turn, minted before anything it does is traced: a
    # `/compress`, the model resolution that builds the agent, and the run.
    turn_id = uuid.uuid4().hex
    with override_run_scope(turn_id=turn_id):
        summary_reply = await handle_forced_summarization(
            ctx=ctx,
            history_manager=history_manager,
            conversation_name=conversation_name,
            user_message=user_message,
            message_history=message_history,
            summarize_commands=config.summarize_commands,
            uis=config.uis,
            summarize_history_fn=summarize_history_fn,
        )
    if summary_reply:
        return summary_reply

    resolved_sandbox = coerce_sandbox(ctx, config.sandbox)
    prompt_ui = resolve_ui(config.uis) if config.uis else get_current_ui()
    sandbox_scope = (
        sandbox_policy(resolved_sandbox)
        if resolved_sandbox is not None
        else nullcontext()
    )
    with sandbox_scope, override_run_scope(ui=prompt_ui):
        effective_sandbox = get_effective_sandbox_policy()
        session_key = get_session_ownership_key(conversation_name)
        containment_state = await asyncio.to_thread(
            resolve_session_containment_state, session_key, effective_sandbox
        )
        with pinned_shell_containment(containment_state):
            system_prompt = task.get_system_prompt(ctx)
        live_context = await task.get_live_context_async(
            ctx,
            inject_memory=not message_history,
            previous_live_context=previous_git_baseline(message_history),
        )
    # The run takes the turn's id, so the agent's model resolution and the run
    # are traced under it.
    with (
        scoped(pending_turn_id, turn_id),
        override_run_scope(turn_id=turn_id),
    ):
        agent = create_task_agent(
            task=task,
            ctx=ctx,
            config=config,
            system_prompt=system_prompt,
            toolsets=toolsets,
            create_agent_fn=create_agent_fn,
        )
        effective_message, effective_attachments = task.get_effective_prompt(
            ctx, user_message, user_attachments, message_history
        )
        output, new_history = await _run_agent_guarding_history(
            task=task,
            ctx=ctx,
            config=config,
            agent=agent,
            history_manager=history_manager,
            conversation_name=conversation_name,
            message_history=message_history,
            user_message=user_message,
            effective_message=effective_message,
            effective_attachments=effective_attachments,
            system_prompt=system_prompt,
            live_context=live_context,
            resolved_sandbox=resolved_sandbox,
            run_agent_fn=run_agent_fn,
        )
    history_manager.update(conversation_name, new_history)
    await asyncio.to_thread(history_manager.save, conversation_name)
    ctx.log_debug(f"All messages: {new_history}")
    return task.post_process_output(output)


async def handle_forced_summarization(
    *,
    ctx: AnyContext,
    history_manager: AnyHistoryManager,
    conversation_name: str,
    user_message: str,
    message_history: list[ModelMessage],
    summarize_commands: list[str],
    uis: list[AnyUI],
    summarize_history_fn: Callable[..., Awaitable[list[ModelMessage]]],
) -> str:
    """Compress history immediately when *user_message* is a summarize command."""
    if (
        not isinstance(user_message, str)
        or user_message.strip() not in summarize_commands
    ):
        return ""
    ctx.print("Compressing conversation history...", plain=True)
    warn_forced_compaction(user_message.strip(), len(message_history))
    # lazy: heavy third-party (via zrb.llm.presentation.ui)
    from zrb.llm.engine.agent.run.setup import session_model_scope

    # `/compress` runs before any agent publishes model bindings; this scope
    # keeps `/model` active instead of falling back to `CFG`.
    with session_model_scope(uis):
        new_history = await summarize_history_fn(
            message_history,
            force=True,
            session_name=conversation_name,
            history_dir=history_manager.storage_dir,
            compaction=CompactionDetail.forced(len(message_history)),
        )
    history_manager.update(conversation_name, new_history)
    await asyncio.to_thread(history_manager.save, conversation_name)
    for ui in uis:
        ui.session.reset_context_usage()
    if new_history == message_history:
        return "Not compressed: the summarizer returned the history unchanged."
    return "Conversation history compressed."


def create_task_agent(
    *,
    task: LLMTask,
    ctx: AnyContext,
    config: LLMExecutionConfig,
    system_prompt: str | None,
    toolsets: list[AbstractToolset[None]] | None,
    create_agent_fn: Callable[..., object],
) -> object:
    """Resolve model hooks, tools, and voice output type to construct the agent."""
    if system_prompt is None:
        system_prompt = task.get_system_prompt(ctx)
    ctx.log_debug(f"SYSTEM PROMPT: {system_prompt}")
    resolved_tools = task.get_all_tools(ctx)
    should_skip_approval = resolve_skip_approval(
        ctx, config.yolo, resolved_tools, config.dynamic_yolo
    )
    resolved_toolsets = toolsets if toolsets is not None else task.get_all_toolsets(ctx)
    final_model = apply_model_hooks(
        task.get_model(ctx), config.model_getter, config.model_renderer
    )
    for ui in config.uis:
        ui.session.model = final_model

    speech_reply_getter = task.structured_speech_reply_getter
    has_structured_speech_reply = (
        speech_reply_getter()
        if speech_reply_getter is not None
        else task.has_structured_speech_reply
    )
    return create_agent_fn(
        model=final_model,
        system_prompt=system_prompt,
        tools=resolved_tools,
        toolsets=resolved_toolsets,
        model_settings=task.get_model_settings(ctx),
        history_processors=config.history_processors,
        capabilities=config.capabilities,
        output_type=voice_output_type(has_structured_speech_reply, final_model),
        yolo=should_skip_approval,
        resolve_model=False,
    )


async def _run_agent_guarding_history(
    *,
    task: LLMTask,
    ctx: AnyContext,
    config: LLMExecutionConfig,
    agent: object,
    history_manager: AnyHistoryManager,
    conversation_name: str,
    message_history: list[ModelMessage],
    user_message: str,
    effective_message: str,
    effective_attachments: list[UserContent] | None,
    system_prompt: str,
    live_context: str,
    resolved_sandbox: SandboxPolicy | None,
    run_agent_fn: Callable[..., Awaitable[tuple[object, list[ModelMessage]]]],
) -> tuple[object, list[ModelMessage]]:
    """Run the agent, checkpointing history as it goes and saving it on failure."""

    async def checkpoint(snapshot: list[ModelMessage]) -> None:
        history_manager.update(conversation_name, snapshot)
        await asyncio.to_thread(
            history_manager.save, conversation_name, write_backup=False
        )

    try:
        return await _run_configured_agent(
            ctx=ctx,
            config=config,
            agent=agent,
            effective_message=effective_message,
            message_history=message_history,
            effective_attachments=effective_attachments,
            system_prompt=system_prompt,
            live_context=live_context,
            resolved_sandbox=resolved_sandbox,
            checkpoint_fn=checkpoint,
            conversation_name=conversation_name,
            run_agent_fn=run_agent_fn,
        )
    except asyncio.CancelledError as ce:
        task.save_cancelled_history(
            history_manager,
            conversation_name,
            message_history,
            user_message,
            partial_run=getattr(ce, "zrb_partial_run", None),
        )
        raise
    except Exception as e:
        task.handle_run_error(
            ctx,
            history_manager,
            conversation_name,
            e,
            partial_run=getattr(e, "zrb_partial_run", None),
        )
        raise e


async def _run_configured_agent(
    *,
    ctx: AnyContext,
    config: LLMExecutionConfig,
    agent: object,
    effective_message: str,
    message_history: list[ModelMessage],
    effective_attachments: list[UserContent] | None,
    system_prompt: str,
    live_context: str,
    resolved_sandbox: SandboxPolicy | None,
    checkpoint_fn: Callable[[list[ModelMessage]], Awaitable[None]],
    conversation_name: str,
    run_agent_fn: Callable[..., Awaitable[tuple[object, list[ModelMessage]]]],
) -> tuple[object, list[ModelMessage]]:
    yolo_value = (
        config.dynamic_yolo()
        if callable(config.dynamic_yolo)
        else get_bool_attr(ctx, config.yolo, False)
    )
    permission_policy = resolve_policy(
        config.permissions if config.permissions is not None else CFG.LLM_PERMISSIONS
    )
    CFG.LOGGER.debug("llm_task Calling run_agent with:")
    CFG.LOGGER.debug(f"  tool_confirmation: {config.tool_confirmation}")
    CFG.LOGGER.debug(f"  approval_channel: {config.approval_channel}")
    return await run_agent_fn(
        agent=agent,
        message=effective_message,
        message_history=message_history,
        limiter=config.llm_limiter,
        attachments=effective_attachments,
        print_fn=lambda *args, **kwargs: ctx.print(*args, **kwargs, plain=True),
        event_handler=None,
        tool_confirmation=config.tool_confirmation,
        hook_manager=config.hook_manager,
        ui=config.uis,
        yolo=yolo_value or None,
        approval_channel=config.approval_channel,
        system_prompt=system_prompt,
        live_context=live_context,
        permission_policy=permission_policy,
        sandbox_policy=resolved_sandbox,
        checkpoint_fn=checkpoint_fn,
        run_scope=conversation_name,
        stream_observers=config.stream_observers,
    )
