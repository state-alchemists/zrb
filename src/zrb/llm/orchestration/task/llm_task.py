"""`LLMTask` — single-shot task that creates a pydantic-ai agent and runs it.

Parts:

  building.py      - post-construction config API and agent/prompt assembly
  history.py       - conversation/history resolution, error & cancellation recovery
  llm_execution.py - single-turn summarization, agent assembly, and execution

`run_agent`, `create_agent`, and `summarize_history` remain bound here as the
test-patch seam passed into `llm_execution.py`.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AsyncExitStack
from typing import TYPE_CHECKING, Unpack

from zrb.attr.type import BoolAttr, StrAttr, StrListAttr
from zrb.context.any_context import AnyContext
from zrb.llm.capabilities.history_manager.any_history_manager import AnyHistoryManager
from zrb.llm.capabilities.hook.manager import HookManager
from zrb.llm.capabilities.hook.manager import hook_manager as default_hook_manager
from zrb.llm.capabilities.permission import PermissionPolicyInput
from zrb.llm.capabilities.prompt.manager import PromptManager
from zrb.llm.capabilities.sandbox import SandboxInput
from zrb.llm.contracts.config.limiter import LLMLimiter
from zrb.llm.contracts.config.limiter import llm_limiter as default_llm_limiter
from zrb.llm.contracts.config.model_resolver import require_model_hook
from zrb.llm.contracts.shared.stream_observer import StreamObserver
from zrb.llm.engine.agent import AnyToolConfirmation, create_agent, run_agent
from zrb.llm.engine.summarizer import summarize_history
from zrb.llm.orchestration.task.building import LLMTaskBuilding
from zrb.llm.orchestration.task.history import LLMTaskHistory
from zrb.llm.orchestration.task.history_config import HistoryConfig
from zrb.llm.orchestration.task.llm_execution import (
    LLMExecutionConfig,
    execute_llm_task_turn,
)
from zrb.llm.orchestration.task.shared_getters import set_default_retry_if
from zrb.task.base.base_task import BaseTask
from zrb.task.base.params import BaseTaskParams

if TYPE_CHECKING:
    from zrb.llm.capabilities.approval.any_approval_channel import AnyApprovalChannel
    from zrb.llm.engine.agent.common import HistoryProcessor
    from zrb.llm.engine.agent.run.partial_run import PartialRunAccumulator
    from zrb.llm.engine.agent.types import (
        AbstractCapability,
        AbstractToolset,
        Model,
        ModelMessage,
        ModelSettings,
        Tool,
        ToolFuncEither,
        UserContent,
    )
    from zrb.llm.orchestration.task.shared_getters import ModelAttr, ToolFactory
    from zrb.llm.presentation.ui.any_ui import AnyUI


class LLMTask(BaseTask):

    #: A direct answer for a task built without the speech getter.
    has_structured_speech_reply: bool = False
    #: A live answer from the speech session, read when the agent is built so
    #: `zrb_init.py` can still change the setting after the task imports.
    structured_speech_reply_getter: Callable[[], bool] | None = None

    def __init__(
        self,
        name: str,
        *,
        system_prompt: Callable[[AnyContext], str | None] | str | None = None,
        prompt_manager: PromptManager | None = None,
        hook_manager: HookManager | None = None,
        active_skills: StrListAttr | None = None,
        tools: list[Tool | ToolFuncEither] | None = None,
        toolsets: list[AbstractToolset[None]] | None = None,
        tool_factories: (
            list[
                Callable[
                    [AnyContext],
                    Tool | ToolFuncEither | list[Tool | ToolFuncEither],
                ]
            ]
            | None
        ) = None,
        toolset_factories: (
            list[Callable[[AnyContext], AbstractToolset[None]]] | None
        ) = None,
        message: StrAttr | None = None,
        attachment: (
            UserContent
            | list[UserContent]
            | Callable[[AnyContext], UserContent | list[UserContent]]
            | None
        ) = None,
        history_processors: list[HistoryProcessor] | None = None,
        capabilities: "list[AbstractCapability[None]] | None" = None,
        llm_limiter: LLMLimiter | None = None,
        model: Callable[[AnyContext], Model | str | None] | Model | str | None = None,
        model_settings: (
            ModelSettings | Callable[[AnyContext], ModelSettings] | None
        ) = None,
        model_getter: (
            "Callable[[str | Model | None], str | Model | None] | None"
        ) = None,
        model_renderer: (
            "Callable[[str | Model | None], str | Model | None] | None"
        ) = None,
        custom_model_names: StrListAttr | None = None,
        conversation_name: StrAttr | None = None,
        history_manager: AnyHistoryManager | None = None,
        tool_confirmation: AnyToolConfirmation = None,
        dynamic_yolo: Callable[..., bool] | None = None,
        permissions: PermissionPolicyInput = None,
        sandbox: SandboxInput | BoolAttr = None,
        yolo: BoolAttr = False,
        ui: AnyUI | None = None,
        approval_channel: AnyApprovalChannel | None = None,
        summarize_commands: list[str] | None = None,
        **kwargs: Unpack[BaseTaskParams],
    ):
        """Define a single-turn LLM task: one prompt in, one response out.

        Use `LLMChatTask` instead when you want an interactive conversation.

        Every value below is a literal unless it is a `Tpl` or a callable, in
        which case it is resolved against the task context at run time.

        Args:
            message: The user message to send. Usually a `Tpl` referencing an
                input, such as `Tpl("{ctx.input.question}")`.
            attachment: Images or files to send alongside the message. A single
                item, a list, or a callable taking the context.
            system_prompt: System prompt text, or a callable taking the context.
                Ignored when `prompt_manager` is given.
            prompt_manager: `PromptManager` composing the system prompt from
                sections. Defaults to one holding only `system_prompt`, with
                no built-in sections.
            active_skills: Names of skills to pre-activate for this task.
            model: The model to use, as a name or a pydantic-ai `Model`. Defaults
                to `CFG.LLM_MODEL`.
            model_settings: Provider settings such as temperature, or a callable
                taking the context.
            model_getter: Callable transforming the resolved base model into the
                active model (e.g. tier switching, A/B testing) — applied before
                `model_renderer`.
            model_renderer: Callable transforming the active model into the
                final pydantic-ai model (e.g. wrapping a tier name into a real
                model string).
            custom_model_names: Extra model names to offer beyond the detected
                ones.
            llm_limiter: Rate and token limiter. Defaults to the shared
                `llm_limiter`.
            capabilities: pydantic-ai capabilities to enable for the run.
            tools: Functions or `Tool`s the model may call.
            toolsets: Toolsets whose tools the model may call.
            tool_factories: Callables building tools per run from the context. Use
                these when a tool must close over resolved inputs.
            toolset_factories: Callables building toolsets per run from the
                context.
            tool_confirmation: Policy deciding which tool calls need approval.
            approval_channel: Channel carrying approval requests to whoever answers
                them. Without one, a call needing approval is denied rather than
                blocking.
            permissions: Policy bounding which files and commands tools may touch.
            sandbox: Whether, and how, tool calls run sandboxed.
            yolo: Skip tool confirmation. True for all tools, or a comma-separated
                string or set naming the tools to auto-approve.
            dynamic_yolo: Callable re-evaluating `yolo` per tool call, called
                with the tool definition and, if it accepts them, the call's
                arguments (`(tool_def, args)`). `arg_pattern` permission rules
                need those arguments.
            conversation_name: Name the conversation is stored under.
            history_manager: Store persisting conversation history across runs.
                Without one, a default file-backed store under LLM_HISTORY_DIR
                is used.
            history_processors: Callables rewriting history before each request,
                run in order. This is the seam summarization uses.
            summarize_commands: Messages that, sent as the whole user message,
                compress the conversation history instead of calling the model.
            hook_manager: `HookManager` supplying lifecycle hooks. Defaults to
                the process-wide `hook_manager`.
            ui: UI receiving streamed output and prompts.

        Every parameter `BaseTask` accepts is also accepted here and behaves
        identically; see `BaseTask` for those.
        """
        set_default_retry_if(kwargs)
        super().__init__(
            name=name,
            **kwargs,
        )
        self._llm_limiter = default_llm_limiter if llm_limiter is None else llm_limiter
        if prompt_manager is None:
            prompt_manager = PromptManager(
                prompts=[system_prompt] if system_prompt else None,
                active_skills=active_skills,
                include_sections=[],
            )
        self._system_prompt = system_prompt
        self._prompt_manager = prompt_manager
        self._hook_manager = (
            default_hook_manager if hook_manager is None else hook_manager
        )
        self._active_skills = active_skills
        self._tools = tools or []
        self._toolsets = toolsets or []
        self._tool_factories = tool_factories or []
        self._toolset_factories = toolset_factories or []
        self._message = message
        self._attachment = attachment
        self._history_processors = history_processors or []
        self._stream_observers: list[StreamObserver] = []
        self._capabilities = capabilities or []
        self._model = model
        self._model_settings = model_settings
        self._model_getter = model_getter
        self._model_renderer = model_renderer
        self._custom_model_names = custom_model_names
        self._conversation_name = conversation_name
        self._history_manager = history_manager
        self._tool_confirmation = tool_confirmation
        self._uis: list[AnyUI] = []
        if ui is not None:
            self._uis.append(ui)
        self._yolo = yolo
        self._ui_factories: list[Callable[..., AnyUI]] = []
        self._dynamic_yolo = dynamic_yolo
        self._permissions = permissions
        self._sandbox = sandbox
        self._approval_channel = approval_channel
        self._summarize_commands = summarize_commands or []
        self._building = LLMTaskBuilding(self)
        self._history = LLMTaskHistory(self)

    @property
    def prompt_manager(self) -> PromptManager:
        """The `PromptManager` composing this task's system prompt.

        Raises:
            ValueError: If the task was built without one.
        """
        if self._prompt_manager is None:
            raise ValueError(f"Task {self.name} doesn't have prompt_manager")
        return self._prompt_manager

    @prompt_manager.setter
    def prompt_manager(self, value: PromptManager) -> None:
        """Replace the `PromptManager` composing this task's system prompt."""
        self._prompt_manager = value

    @property
    def tools(self) -> "list[Tool | ToolFuncEither]":
        """Tools this task's agent may call (excluding factory-resolved ones)."""
        return self._tools

    @tools.setter
    def tools(self, value: "list[Tool | ToolFuncEither]") -> None:
        """Replace the tool list wholesale."""
        self._tools = value

    @property
    def toolsets(self) -> "list[AbstractToolset[None]]":
        """Pydantic-ai toolsets this task's agent may call."""
        return self._toolsets

    @toolsets.setter
    def toolsets(self, value: "list[AbstractToolset[None]]") -> None:
        """Replace the toolset list wholesale (see `tools` setter)."""
        self._toolsets = value

    def set_ui(self, ui: "AnyUI | None") -> None:
        """Replace every attached UI with `ui`, or detach all when None."""
        self._building.set_ui(ui)

    def append_ui(self, ui: "AnyUI") -> None:
        """Attach one more UI, keeping those already attached."""
        self._building.append_ui(ui)

    def get_uis(self) -> "list[AnyUI]":
        """Return a copy of every currently attached UI."""
        return self._building.get_uis()

    @property
    def tool_confirmation(self) -> AnyToolConfirmation:
        """Policy deciding which tool calls need the user to approve them."""
        return self._tool_confirmation

    @tool_confirmation.setter
    def tool_confirmation(self, value: AnyToolConfirmation) -> None:
        self._tool_confirmation = value

    @property
    def approval_channel(self) -> "AnyApprovalChannel | None":
        """Channel carrying approval requests to whoever answers them."""
        return self._approval_channel

    @approval_channel.setter
    def approval_channel(self, value: "AnyApprovalChannel | None") -> None:
        self._approval_channel = value

    @property
    def history_manager(self) -> AnyHistoryManager | None:
        """Store that persists conversation history across runs."""
        return self._history_manager

    @history_manager.setter
    def history_manager(self, value: AnyHistoryManager | None) -> None:
        self._history_manager = value

    @property
    def permissions(self) -> PermissionPolicyInput:
        """Policy bounding which files and commands the agent's tools may touch."""
        return self._permissions

    @permissions.setter
    def permissions(self, value: PermissionPolicyInput) -> None:
        self._permissions = value

    @property
    def sandbox(self) -> "SandboxInput | BoolAttr":
        """Whether, and how, tool calls run inside a sandbox."""
        return self._sandbox

    @sandbox.setter
    def sandbox(self, value: "SandboxInput | BoolAttr") -> None:
        self._sandbox = value

    def append_hook_factory(self, *factory: Callable[[HookManager], None]) -> None:
        """Register one or more hook factories on this task's hook manager."""
        self._building.append_hook_factory(*factory)

    @property
    def custom_model_names(self) -> "StrListAttr | None":
        """Extra model names offered by the model picker, beyond the detected ones."""
        return self._custom_model_names

    @custom_model_names.setter
    def custom_model_names(self, value: "StrListAttr | None") -> None:
        self._custom_model_names = value

    def append_toolset(self, *toolset: "AbstractToolset") -> None:
        """Add pydantic-ai toolsets whose tools the agent may call."""
        self._building.append_toolset(*toolset)

    def append_toolset_factory(
        self, *factory: "Callable[[AnyContext], AbstractToolset[None]]"
    ) -> None:
        """Add factories building toolsets per run, from the task context."""
        self._building.append_toolset_factory(*factory)

    def append_tool(self, *tool: "Tool | ToolFuncEither") -> None:
        """Add tools the agent may call."""
        self._building.append_tool(*tool)

    def append_tool_factory(
        self,
        *factory: "Callable[[AnyContext], Tool | ToolFuncEither | list[Tool | ToolFuncEither]]",
    ) -> None:
        """Add factories building tools per run, from the task context."""
        self._building.append_tool_factory(*factory)

    def append_history_processor(self, *processor: "HistoryProcessor") -> None:
        """Add processors that rewrite conversation history before each request."""
        self._building.append_history_processor(*processor)

    @property
    def hook_manager(self) -> HookManager:
        """The hook manager this task's lifecycle hooks run through."""
        return self._hook_manager

    @hook_manager.setter
    def hook_manager(self, value: HookManager) -> None:
        self._hook_manager = value

    @property
    def uis(self) -> "list[AnyUI]":
        """Every currently attached UI (mutable in place, e.g. `append_ui`)."""
        return self._uis

    @uis.setter
    def uis(self, value: "list[AnyUI]") -> None:
        self._uis = value

    @property
    def prompt_manager_attr(self) -> "PromptManager | None":
        """The raw prompt manager, or None when the task has none."""
        return self._prompt_manager

    @prompt_manager_attr.setter
    def prompt_manager_attr(self, value: "PromptManager | None") -> None:
        self._prompt_manager = value

    @property
    def tool_factories(self) -> "list[ToolFactory]":
        """Factories building tools per run, from the task context."""
        return self._tool_factories

    @tool_factories.setter
    def tool_factories(self, value: "list[ToolFactory]") -> None:
        self._tool_factories = value

    @property
    def toolset_factories(
        self,
    ) -> "list[Callable[[AnyContext], AbstractToolset[None]]]":
        """Factories building toolsets per run, from the task context."""
        return self._toolset_factories

    @toolset_factories.setter
    def toolset_factories(
        self, value: "list[Callable[[AnyContext], AbstractToolset[None]]]"
    ) -> None:
        self._toolset_factories = value

    @property
    def history_processors(self) -> "list[HistoryProcessor]":
        """Processors rewriting conversation history before each request."""
        return self._history_processors

    @history_processors.setter
    def history_processors(self, value: "list[HistoryProcessor]") -> None:
        self._history_processors = value

    @property
    def stream_observers(self) -> "list[StreamObserver]":
        """Callables seeing every event the run streams."""
        return self._stream_observers

    def append_stream_observer(self, *observer: "StreamObserver") -> None:
        """Add observers after those already registered."""
        self._stream_observers += list(observer)

    def prepend_stream_observer(self, *observer: "StreamObserver") -> None:
        """Add observers before those already registered."""
        self._stream_observers[0:0] = observer

    def set_stream_observers(self, observers: "list[StreamObserver]") -> None:
        """Replace the stream observers with a copy of *observers*."""
        self._stream_observers = list(observers)

    def remove_stream_observer(self, observer: "StreamObserver") -> None:
        """Drop *observer*. A no-op if it is not registered."""
        if observer in self._stream_observers:
            self._stream_observers.remove(observer)

    @property
    def model_attr(self) -> "ModelAttr":
        """The raw model attribute, unrendered."""
        return self._model

    @property
    def model_settings_attr(
        self,
    ) -> "ModelSettings | Callable[[AnyContext], ModelSettings] | None":
        """The raw model-settings attribute, unrendered."""
        return self._model_settings

    def get_all_tools(self, ctx: AnyContext) -> "list[Tool | ToolFuncEither]":
        """Get all tools including those resolved from factories."""
        return self._building.get_all_tools(ctx)

    def get_all_toolsets(self, ctx: AnyContext) -> "list[AbstractToolset[None]]":
        """Get all toolsets including those resolved from factories."""
        return self._building.get_all_toolsets(ctx)

    def get_system_prompt(self, ctx: AnyContext) -> str:
        """Compose the full system prompt for this run."""
        return self._building.get_system_prompt(ctx)

    def get_live_context(
        self,
        ctx: AnyContext,
        inject_memory: bool = False,
        previous_live_context: str | None = None,
    ) -> str:
        """Render the per-turn ``<live-context>`` block injected into the user turn."""
        return self._building.get_live_context(
            ctx, inject_memory, previous_live_context
        )

    async def get_live_context_async(
        self,
        ctx: AnyContext,
        inject_memory: bool = False,
        previous_live_context: str | None = None,
    ) -> str:
        """``get_live_context`` for async callers."""
        return await self._building.get_live_context_async(
            ctx, inject_memory, previous_live_context
        )

    def get_model_settings(self, ctx: AnyContext) -> "ModelSettings | None":
        """The task's model settings, falling back to the LLM config's."""
        return self._building.get_model_settings(ctx)

    def get_model(self, ctx: AnyContext) -> "str | Model":
        """The task's model, rendered against *ctx*, falling back to the config's."""
        return self._building.get_model(ctx)

    @property
    def conversation_name_attr(self) -> "StrAttr | None":
        """The raw conversation-name attribute, unrendered."""
        return self._conversation_name

    @property
    def history_config(self) -> HistoryConfig:
        """The history knobs as a `HistoryConfig`, recomputed on each read."""
        return HistoryConfig(
            history_manager=self._history_manager,
            conversation_name=self._conversation_name,
        )

    def get_history_manager(self, ctx: AnyContext) -> AnyHistoryManager:
        """The configured history manager, or a default file-backed one."""
        return self._history.get_history_manager(ctx)

    def get_conversation_name(self, ctx: AnyContext) -> str:
        """The configured conversation name, or a fresh random one when blank."""
        return self._history.get_conversation_name(ctx)

    def get_effective_prompt(
        self,
        ctx: AnyContext,
        user_message: str,
        user_attachments: "list[UserContent] | None",
        message_history: "list[ModelMessage]",
    ) -> "tuple[str, list[UserContent] | None]":
        """The message to send this attempt, plus the attachments to send with it."""
        return self._history.get_effective_prompt(
            ctx, user_message, user_attachments, message_history
        )

    def is_context_length_error(self, error: Exception) -> bool:
        """Return True when the error is a model context-length / prompt-too-long rejection."""
        return self._history.is_context_length_error(error)

    def handle_run_error(
        self,
        ctx: AnyContext,
        history_manager: AnyHistoryManager,
        conversation_name: str,
        error: Exception,
        partial_run: "PartialRunAccumulator | None" = None,
    ) -> None:
        """Persist what a failed run leaves behind, so the next retry sees it."""
        self._history.handle_run_error(
            ctx, history_manager, conversation_name, error, partial_run
        )

    def save_cancelled_history(
        self,
        history_manager: AnyHistoryManager,
        conversation_name: str,
        message_history: "list[ModelMessage]",
        user_message: str,
        partial_run: "PartialRunAccumulator | None" = None,
    ) -> None:
        """Save partial history when a run is cancelled by the user (e.g. Escape)."""
        self._history.save_cancelled_history(
            history_manager,
            conversation_name,
            message_history,
            user_message,
            partial_run,
        )

    def post_process_output(self, output: object) -> object:
        """Strip terminal styling from a string result; pass anything else through."""
        return self._history.post_process_output(output)

    @property
    def model_getter(
        self,
    ) -> "Callable[[str | Model | None], str | Model | None] | None":
        """Callable mapping the base model to the active one; runs before `model_renderer`."""
        return self._model_getter

    @model_getter.setter
    def model_getter(
        self, value: "Callable[[str | Model | None], str | Model | None] | None"
    ) -> None:
        """Replace the model-getter hook, or None to remove it."""
        self._model_getter = require_model_hook(value, f"{self.name}.model_getter")

    @property
    def model_renderer(
        self,
    ) -> "Callable[[str | Model | None], str | Model | None] | None":
        """Callable mapping the active model to the final one; runs after `model_getter`."""
        return self._model_renderer

    @model_renderer.setter
    def model_renderer(
        self, value: "Callable[[str | Model | None], str | Model | None] | None"
    ) -> None:
        """Replace the model-renderer hook, or None to remove it."""
        self._model_renderer = require_model_hook(value, f"{self.name}.model_renderer")

    @property
    def llm_limiter(self) -> LLMLimiter:
        """Rate and token limiter throttling this task's requests."""
        return self._llm_limiter

    async def _exec_action(self, ctx: AnyContext) -> object:
        # Resolve toolset factories once so entered instances match the agent.
        toolsets = self.get_all_toolsets(ctx)
        async with AsyncExitStack() as stack:
            for toolset in toolsets:
                if hasattr(toolset, "__aenter__"):
                    await stack.enter_async_context(toolset)

            return await execute_llm_task_turn(
                self,
                ctx,
                self._create_execution_config(),
                toolsets=toolsets,
                create_agent_fn=create_agent,
                run_agent_fn=run_agent,
                summarize_history_fn=summarize_history,
            )

    def _create_execution_config(self) -> LLMExecutionConfig:
        return LLMExecutionConfig(
            message=self._message,
            attachment=self._attachment,
            summarize_commands=self._summarize_commands,
            uis=self._uis,
            yolo=self._yolo,
            dynamic_yolo=self._dynamic_yolo,
            permissions=self._permissions,
            sandbox=self._sandbox,
            llm_limiter=self._llm_limiter,
            tool_confirmation=self._tool_confirmation,
            hook_manager=self._hook_manager,
            approval_channel=self._approval_channel,
            stream_observers=self._stream_observers,
            history_processors=self._history_processors,
            capabilities=self._capabilities,
            model_getter=self._model_getter,
            model_renderer=self._model_renderer,
        )
