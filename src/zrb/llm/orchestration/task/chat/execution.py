"""`LLMChatTask` execution part: `exec_action`, inner `LLMTask` construction,
and tool/model resolution. What the session holds afterwards is `teardown.py`.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, fields
from typing import TYPE_CHECKING, cast

from zrb.attr.tpl import Tpl
from zrb.config.config import CFG
from zrb.context.any_context import AnyContext
from zrb.env.any_env import AnyEnv
from zrb.input.bool_input import BoolInput
from zrb.input.str_input import StrInput
from zrb.llm.capabilities.approval import resolve_approval_channel
from zrb.llm.capabilities.hook.manager import HookManager
from zrb.llm.capabilities.sandbox import coerce_sandbox
from zrb.llm.capabilities.tool_call.batch_nudge import create_batch_nudge_processor
from zrb.llm.capabilities.tool_call.handler import ToolCallHandler
from zrb.llm.contracts.shared.agent_state import get_current_ui
from zrb.llm.contracts.shared.factory_resolver import resolve_factory_items
from zrb.llm.contracts.shared.feature_config import STRUCTURED_REPLY_GETTER
from zrb.llm.contracts.util.attachment import get_attachments
from zrb.llm.engine.agent.run.skip_approval import create_skip_approval_decision
from zrb.llm.engine.agent.run.tool_capabilities import (
    create_capability_map,
    register_tool_capabilities,
)
from zrb.llm.engine.summarizer import create_summarizer_history_processor
from zrb.llm.orchestration.task.chat.persistence import (
    create_session_history_config,
    resolve_history_manager,
)
from zrb.llm.orchestration.task.chat.teardown import (
    release_chat_resources,
    settle_background_hooks,
)
from zrb.llm.orchestration.task.llm_task import LLMTask
from zrb.llm.orchestration.task.shared_getters import (
    resolve_all_tools,
    resolve_all_toolsets,
    resolve_conversation_name,
    resolve_model,
    resolve_system_prompt,
)
from zrb.llm.presentation.ui.fallback.resolution import resolve_ui
from zrb.util.attr import get_attr, get_bool_attr, get_str_attr
from zrb.xcom.xcom import Xcom

if TYPE_CHECKING:
    from zrb.llm.capabilities.approval.any_approval_channel import AnyApprovalChannel
    from zrb.llm.capabilities.history_manager.any_history_manager import (
        AnyHistoryManager,
    )
    from zrb.llm.capabilities.sandbox import SandboxPolicy
    from zrb.llm.engine.agent import AnyToolConfirmation
    from zrb.llm.engine.agent.types import (
        AbstractCapability,
        AbstractToolset,
        Model,
        Tool,
        ToolFuncEither,
    )
    from zrb.llm.orchestration.task.chat.task import LLMChatTask
    from zrb.llm.orchestration.task.history_config import HistoryConfig
    from zrb.llm.presentation.ui.any_ui import AnyUI


def parse_yolo_value(value: object) -> "bool | frozenset[str]":
    """Parse a yolo input value into bool or frozenset of tool names.

    - bool True/False → returned as-is
    - "true"/"1"/"yes" → True (full yolo)
    - ""/"false"/"0"/"no" → False (no yolo)
    - "Write,Edit" → frozenset({"Write", "Edit"}) (selective yolo)
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, (set, frozenset)):
        return frozenset(value)
    if not value:
        return False
    s = str(value).strip()
    if not s or s.lower() in ("false", "0", "no", "none"):
        return False
    if s.lower() in ("true", "1", "yes"):
        return True
    tools = frozenset(t.strip() for t in s.split(",") if t.strip())
    return tools if tools else False


@dataclass(frozen=True)
class _InnerTaskResolution:
    """Values `_create_llm_task_core` needs, computed by `_resolve_inner_task_config`."""

    tool_confirmation: "AnyToolConfirmation"
    ui: "AnyUI | None"
    approval_channel: "AnyApprovalChannel | None"
    hook_manager: HookManager
    sandbox: "SandboxPolicy | None"
    history: "HistoryConfig"
    should_skip_approval: Callable[..., bool]


class ChatExecution:
    """Execution + resource lifecycle for LLMChatTask."""

    def __init__(self, llm_chat_task: "LLMChatTask") -> None:
        self._llm_chat_task = llm_chat_task

    def get_system_prompt(self, ctx: AnyContext) -> str:
        """Compose the full system prompt for this run."""
        return resolve_system_prompt(ctx, self._llm_chat_task.prompt_manager)

    async def exec_action(self, ctx: AnyContext) -> object:
        initial_conversation_name = self._get_initial_conversation_name(ctx)
        raw_yolo = get_attr(ctx, self._llm_chat_task.yolo, "")
        initial_yolo = parse_yolo_value(raw_yolo)
        yolo_xcom_key = self._llm_chat_task.ui_config.yolo_xcom_key
        if yolo_xcom_key not in ctx.xcom:
            ctx.xcom[yolo_xcom_key] = Xcom()
        ctx.xcom[yolo_xcom_key].set(initial_yolo)

        initial_message = get_attr(ctx, self._llm_chat_task.message, "")
        initial_attachments = get_attachments(ctx, self._llm_chat_task.attachment)
        interactive = get_bool_attr(ctx, self._llm_chat_task.interactive, True)
        history_manager = resolve_history_manager(self._llm_chat_task)

        effective_enable_rewind = (
            CFG.LLM_REWIND_ENABLED
            if self._llm_chat_task.enable_rewind is None
            else self._llm_chat_task.enable_rewind
        )
        effective_snapshot_dir = get_str_attr(
            ctx, self._llm_chat_task.snapshot_dir, CFG.LLM_SNAPSHOT_DIR
        )

        ui_commands = self._get_ui_commands()

        # Resolved against the *parent* context, so a tool factory sees the
        # chat task's inputs rather than the inner task's.
        resolved_tools = self.get_all_tools(ctx)
        resolved_toolsets = self.get_all_toolsets(ctx)

        # Lets the system_context section surface model-specific notes. Re-set
        # on every exec because `/model` updates ctx.input.model.
        self._llm_chat_task.prompt_manager.model = self.get_model(ctx)

        llm_task_core = self._create_llm_task_core(
            ctx,
            initial_conversation_name,
            ui_commands["summarize"],
            history_manager,
            interactive,
            resolved_tools,
            resolved_toolsets,
            resolve_factory_items(
                self._llm_chat_task.capabilities,
                self._llm_chat_task.capability_factories,
                ctx,
            ),
        )

        if not interactive:
            try:
                return await self._llm_chat_task.run_non_interactive_session(
                    ctx=ctx,
                    llm_task_core=llm_task_core,
                    history_manager=history_manager,
                    ui_commands=ui_commands,
                    initial_message=initial_message,
                    initial_conversation_name=initial_conversation_name,
                    initial_yolo=initial_yolo,
                    initial_attachments=initial_attachments,
                )
            finally:
                await settle_background_hooks(self._llm_chat_task)

        try:
            return await self._llm_chat_task.run_interactive_session(
                ctx=ctx,
                llm_task_core=llm_task_core,
                history_manager=history_manager,
                ui_commands=ui_commands,
                initial_message=initial_message,
                initial_conversation_name=initial_conversation_name,
                initial_yolo=initial_yolo,
                initial_attachments=initial_attachments,
                enable_rewind=effective_enable_rewind,
                snapshot_dir=effective_snapshot_dir,
            )
        finally:
            await release_chat_resources(self._llm_chat_task)

    def get_all_tools(self, ctx: AnyContext) -> list[Tool | ToolFuncEither]:
        """Get all tools including those resolved from factories using parent context."""
        return resolve_all_tools(
            ctx, self._llm_chat_task.tools, self._llm_chat_task.tool_factories
        )

    def get_all_toolsets(self, ctx: AnyContext) -> list[AbstractToolset[None]]:
        """Get all toolsets including those resolved from factories using parent context."""
        return resolve_all_toolsets(
            ctx, self._llm_chat_task.toolsets, self._llm_chat_task.toolset_factories
        )

    def get_ui_conversation_name(
        self, ui: "AnyUI", initial_conversation_name: str
    ) -> str:
        """Get the current conversation name from the UI, or fall back to the
        initial name."""
        return ui.session.conversation_session_name or initial_conversation_name

    def get_model(self, ctx: AnyContext) -> str | Model:
        """Resolve the model for this run, falling back to `CFG.LLM_MODEL`."""
        return resolve_model(ctx, self._llm_chat_task.model)

    def _get_ui_commands(self) -> dict[str, list[str]]:
        """The UI slash-command aliases keyed by command name."""
        ui_config = self._llm_chat_task.ui_config
        return {
            field.name.removesuffix("_commands"): list(getattr(ui_config, field.name))
            for field in fields(ui_config)
            if field.name.endswith("_commands")
        }

    def _create_llm_task_core(
        self,
        ctx: AnyContext,
        initial_conversation_name: str,
        summarize_commands: list[str],
        history_manager: AnyHistoryManager,
        interactive: bool,
        resolved_tools: list[Tool | ToolFuncEither],
        resolved_toolsets: list[AbstractToolset[None]],
        capabilities: "list[AbstractCapability[None]]",
    ) -> LLMTask:
        """Create the inner LLMTask that handles the actual processing."""
        llm_chat_task = self._llm_chat_task
        resolved = self._resolve_inner_task_config(
            ctx, history_manager, interactive, resolved_tools
        )

        llm_task = LLMTask(
            name=f"{llm_chat_task.name}-process",
            # One `async_run` is one conversation turn, which is not safely
            # repeatable: tools have already run and been checkpointed to
            # history. Transient provider errors are retried per request by the
            # agent's retry_loop (CFG.LLM_API_MAX_RETRIES) instead.
            retries=0,
            input=[
                StrInput("message", "Message"),
                StrInput("session", "Conversation Session"),
                BoolInput("yolo", "YOLO Mode"),
                StrInput("attachments", "Attachments"),
                StrInput("model", "Model"),
            ],
            env=cast(list[AnyEnv | None], llm_chat_task.envs),
            system_prompt=llm_chat_task.system_prompt,
            prompt_manager=llm_chat_task.prompt_manager,
            active_skills=llm_chat_task.active_skills,
            tools=[],
            toolsets=resolved_toolsets,
            tool_factories=[_chat_tool_surface(llm_chat_task, ctx)],
            history_processors=llm_chat_task.history_processors,
            capabilities=capabilities,
            llm_limiter=llm_chat_task.llm_limiter,
            history_manager=resolved.history.history_manager,
            hook_manager=resolved.hook_manager,
            tool_confirmation=resolved.tool_confirmation,
            ui=resolved.ui,
            approval_channel=resolved.approval_channel,
            permissions=llm_chat_task.permissions,
            sandbox=resolved.sandbox,
            message=Tpl("{ctx.input.message}"),
            conversation_name=resolved.history.conversation_name,
            yolo=Tpl("{ctx.input.yolo}"),
            dynamic_yolo=resolved.should_skip_approval,
            attachment=lambda ctx: ctx.input.attachments,
            model=lambda ctx: ctx.input.get("model"),
            model_settings=llm_chat_task.model_settings,
            model_getter=llm_chat_task.model_getter,
            model_renderer=llm_chat_task.model_renderer,
            summarize_commands=summarize_commands,
        )
        # The getter reads the setting when the turn's agent is built, after
        # `zrb_init.py` has had its turn. A resumed delegated chat task has no
        # getter and keeps the ordinary string answer.
        llm_task.structured_speech_reply_getter = getattr(
            llm_chat_task, STRUCTURED_REPLY_GETTER, None
        )
        llm_task.set_stream_observers(llm_chat_task.stream_observers)
        archive_manager = resolved.history.history_manager
        llm_task.append_history_processor(
            create_summarizer_history_processor(
                # Resolved per request, not captured here: `/save` or `/load`
                # renames the conversation while this task is still running.
                session_name=lambda: _get_compaction_session_name(
                    initial_conversation_name
                ),
                # Beside the history files this manager writes, not a fixed dir.
                history_dir=(
                    archive_manager.storage_dir if archive_manager is not None else None
                ),
            )
        )
        # After the summarizer: a compaction in the same pass cannot trim the
        # nudge away, and the nudge is never counted as history worth compacting.
        llm_task.append_history_processor(create_batch_nudge_processor())
        return llm_task

    def _resolve_inner_task_config(
        self,
        ctx: AnyContext,
        history_manager: AnyHistoryManager,
        interactive: bool,
        resolved_tools: list[Tool | ToolFuncEither],
    ) -> "_InnerTaskResolution":
        """Resolve confirmation/UI mode, approval channel, per-run hook manager,
        sandbox and history override for the inner task."""
        llm_chat_task = self._llm_chat_task
        tool_confirmation = llm_chat_task.tool_confirmation
        ui = llm_chat_task.uis if llm_chat_task.uis else None

        if interactive:
            # The interactive UI handles confirmation itself.
            tool_confirmation = None
            ui = None
        elif (
            llm_chat_task.tool_policies
            or llm_chat_task.response_handlers
            or llm_chat_task.argument_formatters
        ):
            if not ui and not llm_chat_task.ui_factories:
                ui = resolve_ui()
            tool_confirmation = ToolCallHandler(
                tool_policies=llm_chat_task.tool_policies,
                argument_formatters=llm_chat_task.argument_formatters,
                response_handlers=llm_chat_task.response_handlers,
            )
        elif not ui and not llm_chat_task.ui_factories:
            # With ui_factories, the non-interactive session attaches their UIs
            # (e.g. the web/SSE HTTPUI) instead of falling back to stdout.
            ui = resolve_ui()

        # Keyed by the LLM-visible tool name; consulted only under a policy.
        cap_by_name = create_capability_map(resolved_tools)
        # The approval cascade reads the same map by name: the part it sees is
        # deferred, and a deferred part carries no capability tag of its own.
        register_tool_capabilities(cap_by_name)

        _should_skip_approval = _create_should_skip_approval(
            ctx, llm_chat_task, cap_by_name
        )

        effective_approval_channel = resolve_approval_channel(
            llm_chat_task.approval_channels
        )

        CFG.LOGGER.debug("llm_chat_task _create_llm_task_core:")
        CFG.LOGGER.debug(f"  tool_confirmation: {tool_confirmation}")
        CFG.LOGGER.debug(f"  effective_approval_channel: {effective_approval_channel}")
        CFG.LOGGER.debug(f"  _approval_channels: {llm_chat_task.approval_channels}")

        hook_manager = (
            HookManager()
            if llm_chat_task.hook_manager is None
            else llm_chat_task.hook_manager
        )
        for factory in llm_chat_task.hook_factories:
            factory(hook_manager)
        # Teardown fires SESSION_END and drains hooks on this exact manager.
        llm_chat_task.active_hook_manager = hook_manager

        # Resolved against the outer context: the inner task's context has no
        # "sandbox" input.
        resolved_sandbox = coerce_sandbox(ctx, llm_chat_task.sandbox)

        resolved_history = create_session_history_config(llm_chat_task, history_manager)

        return _InnerTaskResolution(
            tool_confirmation=tool_confirmation,
            ui=cast("AnyUI | None", ui),
            approval_channel=effective_approval_channel,
            hook_manager=hook_manager,
            sandbox=resolved_sandbox,
            history=resolved_history,
            should_skip_approval=_should_skip_approval,
        )

    def _get_initial_conversation_name(self, ctx: AnyContext) -> str:
        return resolve_conversation_name(ctx, self._llm_chat_task.conversation_name)


def _get_compaction_session_name(initial_conversation_name: str) -> str:
    """The conversation a compaction archives under, as the run's UI names it now.

    Without a UI (a headless run) it is the name this run started with, never a
    fresh random one: a new name per compaction would scatter one conversation's
    archives across directories no `/load` can find.
    """
    ui = get_current_ui()
    name = ui.session.conversation_session_name if ui is not None else ""
    return name or initial_conversation_name


def _chat_tool_surface(
    llm_chat_task: "LLMChatTask", ctx: AnyContext
) -> "Callable[[AnyContext], list[Tool | ToolFuncEither]]":
    """The chat's tool surface, resolved again for every turn against the chat's context."""

    def _surface(_turn_ctx: AnyContext) -> "list[Tool | ToolFuncEither]":
        return resolve_all_tools(ctx, llm_chat_task.tools, llm_chat_task.tool_factories)

    return _surface


def _create_should_skip_approval(ctx, llm_chat_task, cap_by_name):
    """Build the predicate deciding whether a tool call skips approval.

    The skeleton is shared with a bare `LLMTask`; what differs is the last
    answer. This task's yolo is a live xcom, read per call, so it is passed as
    the fallback rather than a snapshot.
    """
    return create_skip_approval_decision(
        cap_by_name,
        lambda tool_def, args: _should_skip_by_yolo(ctx, llm_chat_task, tool_def, args),
    )


def _should_skip_by_yolo(ctx, llm_chat_task, tool_def, args=None) -> bool:
    """Whether YOLO covers this call; the xcom holds a bool or a frozenset of names.

    A hard ask never reaches here: the caller refuses to skip one before asking
    this (see `_create_should_skip_approval`).
    """
    yolo_xcom_key = llm_chat_task.ui_config.yolo_xcom_key
    if yolo_xcom_key not in ctx.xcom:
        return False
    yolo_value = ctx.xcom[yolo_xcom_key].get(False)
    if isinstance(yolo_value, bool):
        return yolo_value
    if isinstance(yolo_value, frozenset) and tool_def is not None:
        return getattr(tool_def, "name", str(tool_def)) in yolo_value
    return False
