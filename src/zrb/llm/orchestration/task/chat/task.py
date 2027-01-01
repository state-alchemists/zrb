"""`LLMChatTask` — the conversational task type behind `zrb llm chat`.

`__init__` and the configuration API live here; runtime behavior lives in:

  execution.py - build the inner LLMTask per turn; teardown.py releases at exit
  running.py   - resolve UIs/triggers/custom commands, run the loop
  persistence.py - the session's history manager and name, and its replay

See docs/agent/llmchat-task-reference.md and docs/architecture/chat-request-tour.md.
"""

from __future__ import annotations

from collections.abc import AsyncIterable, Callable
from typing import TYPE_CHECKING, Unpack

from zrb.attr.type import BoolAttr, StrAttr, StrListAttr
from zrb.context.any_context import AnyContext
from zrb.llm.capabilities.history_manager.any_history_manager import AnyHistoryManager
from zrb.llm.capabilities.hook.manager import HookManager
from zrb.llm.capabilities.prompt.manager import PromptManager
from zrb.llm.capabilities.tool_call import (
    ArgumentFormatter,
    ResponseHandler,
    ToolPolicy,
)
from zrb.llm.contracts.config.limiter import LLMLimiter
from zrb.llm.contracts.config.ui_config import UIConfig
from zrb.llm.engine.agent import AnyToolConfirmation
from zrb.llm.orchestration.custom_command.any_custom_command import AnyCustomCommand
from zrb.llm.orchestration.task.chat.collections_mixin import (  # noqa: F401
    CapabilityFactory,
    ChatCollectionsMixin,
)
from zrb.llm.orchestration.task.chat.config_mixin import ChatConfigMixin
from zrb.llm.orchestration.task.chat.execution import ChatExecution
from zrb.llm.orchestration.task.chat.running import ChatRunning
from zrb.llm.orchestration.task.chat.teardown import (
    release_chat_resources,
    settle_background_hooks,
)
from zrb.llm.orchestration.task.shared_getters import set_default_retry_if
from zrb.llm.orchestration.task.surface_mixin import LLMTaskSurfaceMixin, remove_first
from zrb.task.base.base_task import BaseTask
from zrb.task.base.params import BaseTaskParams

if TYPE_CHECKING:
    from rich.theme import Theme

    from zrb.llm.capabilities.approval.any_approval_channel import AnyApprovalChannel
    from zrb.llm.capabilities.permission import PermissionPolicyInput
    from zrb.llm.capabilities.sandbox import SandboxInput
    from zrb.llm.contracts.types import (
        AbstractCapability,
        AbstractToolset,
        Model,
        ModelSettings,
        Tool,
        ToolFuncEither,
        UserContent,
    )
    from zrb.llm.engine.agent.common import HistoryProcessor
    from zrb.llm.orchestration.task.chat.running import (
        InteractiveSessionRunArgs,
        SessionRunArgs,
        UIFactory,
    )
    from zrb.llm.presentation.ui.any_ui import AnyUI


class LLMChatTask(ChatConfigMixin, ChatCollectionsMixin, LLMTaskSurfaceMixin, BaseTask):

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
        permissions: "PermissionPolicyInput" = None,
        sandbox: "SandboxInput | BoolAttr" = None,
        yolo: BoolAttr = False,
        ui: AnyUI | None = None,
        ui_factory: "UIFactory | None" = None,
        approval_channel: AnyApprovalChannel | None = None,
        ui_config: "UIConfig | None" = None,
        custom_commands: (
            list[
                AnyCustomCommand
                | Callable[[], AnyCustomCommand | list[AnyCustomCommand]]
            ]
            | None
        ) = None,
        triggers: list[Callable[[], AsyncIterable[object]]] | None = None,
        response_handlers: list[ResponseHandler] | None = None,
        tool_policies: list[ToolPolicy] | None = None,
        argument_formatters: list[ArgumentFormatter] | None = None,
        markdown_theme: "Theme | None" = None,
        enable_rewind: bool | None = None,
        snapshot_dir: StrAttr | None = None,
        include_default_ui: bool = True,
        interactive: BoolAttr = True,
        **kwargs: Unpack[BaseTaskParams],
    ):
        """Define an interactive LLM chat session, as `zrb llm chat` does.

        Builds an inner `LLMTask` per turn and drives it through one or more UIs.
        For a single non-interactive prompt, use `LLMTask` directly.

        Every value below is a literal unless it is a `Tpl` or a callable, in
        which case it is resolved against the task context at run time.

        Args:
            message: Initial message to send before handing over to the user.
                Leave unset to start with an empty prompt.
            attachment: Images or files to send with the initial message. A
                single item, a list, or a callable taking the context.
            system_prompt: System prompt text, or a callable taking the context.
                Ignored when `prompt_manager` is given.
            prompt_manager: `PromptManager` composing the system prompt from
                sections. Defaults to one holding only `system_prompt`, with
                no built-in sections.
            active_skills: Names of skills to pre-activate for the session.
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
            custom_model_names: Extra names offered by the model picker, beyond the
                detected ones.
            llm_limiter: Rate and token limiter. Defaults to the shared
                `llm_limiter`.
            capabilities: pydantic-ai capabilities to enable for the run.
            tools: Functions or `Tool`s the model may call.
            toolsets: Toolsets whose tools the model may call.
            tool_factories: Callables building tools per run from the context. Use
                these when a tool must close over resolved inputs.
            toolset_factories: Callables building toolsets per run from the
                context.
            hook_manager: `HookManager` supplying lifecycle hooks. Unlike
                `LLMTask`, defaults to a fresh manager per run so one session's
                hooks cannot leak into the next. Use `append_hook_factory` to
                just register hooks.
            tool_confirmation: Policy deciding which tool calls need approval.
            tool_policies: Callables deciding whether a call is allowed, denied, or
                needs confirmation. The first to return a verdict decides.
            response_handlers: Callables interpreting the user's answer to a
                tool-approval prompt. The first to return a verdict decides.
            argument_formatters: Callables controlling how tool-call arguments are
                displayed. All run in order; the last non-`None` result wins.
                The built-in `Write`/`Edit` diff formatters are appended after
                these.
            approval_channel: Channel carrying approval requests to whoever answers
                them. Installed on the UI when set.
            permissions: Policy bounding which files and commands tools may touch.
            sandbox: Whether, and how, tool calls run sandboxed.
            yolo: Skip tool confirmation. True for all tools, or a comma-separated
                string or set naming the tools to auto-approve.
            ui_config: `UIConfig` with slash-command aliases, assistant identity
                texts, the yolo xcom key and model-picker options. Unset
                fields keep their `CFG` default.
            conversation_name: Name the conversation is stored under.
            history_manager: Store persisting conversation history across runs.
                Without one, a default file-backed store under LLM_HISTORY_DIR
                is used.
            history_processors: Callables rewriting history before each request,
                run in order. This is the seam summarization uses.
            enable_rewind: Whether the session can roll back to an earlier turn.
                Defaults to `LLM_REWIND_ENABLED` (on).
            snapshot_dir: Directory holding rewind snapshots. Defaults to
                `LLM_SNAPSHOT_DIR` (`~/.zrb/llm-snapshots`).
            ui: A ready-made UI to drive the session with.
            ui_factory: Callable building the UI once the run's context is known.
                Prefer this over `ui` when the UI depends on resolved inputs.
            include_default_ui: Whether to attach the built-in terminal UI
                alongside any supplied one.
            interactive: Whether the session prompts the user. Set False to run
                `message` and exit.
            custom_commands: Extra slash commands, as `AnyCustomCommand`s or
                callables returning them.
            markdown_theme: Rich theme used to render the assistant's markdown.
            triggers: Callables returning async iterables whose items -- a string,
                or a `TriggerMessage` carrying attachments -- become user turns.

        Every parameter `BaseTask` accepts is also accepted here and behaves
        identically; see `BaseTask` for those.
        """
        # A chat turn is interactive, so a silent retry replays the user's
        # message. BaseTask defaults to 2.
        kwargs.setdefault("retries", 0)
        set_default_retry_if(kwargs)
        super().__init__(name=name, **kwargs)
        self._init_llm_surface(
            owner_name=self.name,
            tools=tools,
            toolsets=toolsets,
            tool_factories=tool_factories,
            toolset_factories=toolset_factories,
            history_processors=history_processors,
            uis=[ui] if ui is not None else [],
            tool_confirmation=tool_confirmation,
            permissions=permissions,
            sandbox=sandbox,
            custom_model_names=custom_model_names,
            conversation_name=conversation_name,
            history_manager=history_manager,
            model_getter=model_getter,
            model_renderer=model_renderer,
        )
        self._init_chat_collections(
            ui_factory=ui_factory,
            approval_channel=approval_channel,
            custom_commands=custom_commands,
            triggers=triggers,
            response_handlers=response_handlers,
            tool_policies=tool_policies,
            argument_formatters=argument_formatters,
        )
        self._init_chat_config(
            owner_name=self.name,
            system_prompt=system_prompt,
            prompt_manager=prompt_manager,
            active_skills=active_skills,
            message=message,
            attachment=attachment,
            model=model,
            model_settings=model_settings,
            capabilities=capabilities,
            llm_limiter=llm_limiter,
            hook_manager=hook_manager,
            yolo=yolo,
            interactive=interactive,
            ui_config=ui_config,
            markdown_theme=markdown_theme,
            include_default_ui=include_default_ui,
            enable_rewind=enable_rewind,
            snapshot_dir=snapshot_dir,
        )
        self._running = ChatRunning(self)
        self._execution = ChatExecution(self)

    def append_ui(self, ui: "AnyUI") -> None:
        """Append a UI, keeping those already attached."""
        self._uis.append(ui)

    def prepend_ui(self, ui: "AnyUI") -> None:
        """Attach *ui* ahead of those already attached."""
        self._uis.insert(0, ui)

    def set_uis(self, uis: "list[AnyUI]") -> None:
        """Replace every attached UI wholesale."""
        self._uis = list(uis)

    def remove_ui(self, ui: "AnyUI") -> None:
        """Detach *ui*. A no-op if it is not attached."""
        remove_first(self._uis, ui)

    def append_toolset(self, *toolset: "AbstractToolset[None]") -> None:
        """Add pydantic-ai toolsets whose tools the agent may call."""
        self._toolsets += list(toolset)

    def prepend_toolset(self, *toolset: "AbstractToolset[None]") -> None:
        """Add toolsets ahead of those already registered."""
        self._toolsets[0:0] = toolset

    def set_toolsets(self, toolsets: "list[AbstractToolset[None]]") -> None:
        """Replace the toolset list wholesale."""
        self._toolsets = list(toolsets)

    def remove_toolset(self, toolset: "AbstractToolset[None]") -> None:
        """Drop *toolset*. A no-op if it is not registered."""
        remove_first(self._toolsets, toolset)

    def append_toolset_factory(
        self, *factory: "Callable[[AnyContext], AbstractToolset[None]]"
    ) -> None:
        """Add factories building toolsets per run, from the task context."""
        self._toolset_factories += list(factory)

    def prepend_toolset_factory(
        self, *factory: "Callable[[AnyContext], AbstractToolset[None]]"
    ) -> None:
        """Add toolset factories ahead of those already registered."""
        self._toolset_factories[0:0] = factory

    def set_toolset_factories(
        self, factories: "list[Callable[[AnyContext], AbstractToolset[None]]]"
    ) -> None:
        """Replace the toolset-factory list wholesale."""
        self._toolset_factories = list(factories)

    def remove_toolset_factory(
        self, factory: "Callable[[AnyContext], AbstractToolset[None]]"
    ) -> None:
        """Drop *factory*. A no-op if it is not registered."""
        remove_first(self._toolset_factories, factory)

    def append_tool(self, *tool: "Tool | ToolFuncEither") -> None:
        """Add tools the agent may call."""
        self._tools += list(tool)

    def prepend_tool(self, *tool: "Tool | ToolFuncEither") -> None:
        """Add tools ahead of those already registered."""
        self._tools[0:0] = tool

    def set_tools(self, tools: "list[Tool | ToolFuncEither]") -> None:
        """Replace the tool list wholesale."""
        self._tools = list(tools)

    def remove_tool(self, tool: "Tool | ToolFuncEither") -> None:
        """Drop *tool*. A no-op if it is not registered."""
        remove_first(self._tools, tool)

    def append_tool_factory(
        self,
        *factory: "Callable[[AnyContext], Tool | ToolFuncEither | list[Tool | ToolFuncEither]]",
    ) -> None:
        """Add factories building tools per run, from the task context."""
        self._tool_factories += list(factory)

    def prepend_tool_factory(
        self,
        *factory: "Callable[[AnyContext], Tool | ToolFuncEither | list[Tool | ToolFuncEither]]",
    ) -> None:
        """Add tool factories ahead of those already registered."""
        self._tool_factories[0:0] = factory

    def set_tool_factories(
        self,
        factories: "list[Callable[[AnyContext], Tool | ToolFuncEither | list[Tool | ToolFuncEither]]]",
    ) -> None:
        """Replace the tool-factory list wholesale."""
        self._tool_factories = list(factories)

    def remove_tool_factory(
        self,
        factory: "Callable[[AnyContext], Tool | ToolFuncEither | list[Tool | ToolFuncEither]]",
    ) -> None:
        """Drop *factory*. A no-op if it is not registered."""
        remove_first(self._tool_factories, factory)

    def append_history_processor(self, *processor: "HistoryProcessor") -> None:
        """Add processors that rewrite conversation history before each request."""
        self._history_processors += list(processor)

    def prepend_history_processor(self, *processor: "HistoryProcessor") -> None:
        """Add processors ahead of those already registered."""
        self._history_processors[0:0] = processor

    def set_history_processors(self, processors: "list[HistoryProcessor]") -> None:
        """Replace the history-processor list wholesale."""
        self._history_processors = list(processors)

    def remove_history_processor(self, processor: "HistoryProcessor") -> None:
        """Drop *processor*. A no-op if it is not registered."""
        remove_first(self._history_processors, processor)

    @property
    def history_manager(self) -> AnyHistoryManager | None:
        """The history manager, or None for the default file-backed store."""
        return self._history_manager

    @history_manager.setter
    def history_manager(self, value: AnyHistoryManager | None) -> None:
        """Set the history manager, or None for the default file-backed store."""
        if value is not None and not isinstance(value, AnyHistoryManager):
            raise TypeError(
                f"{self.name}.history_manager must be an AnyHistoryManager or "
                f"None, got {type(value).__name__}. Subclass "
                f"zrb.llm.capabilities.history_manager.any_history_manager.AnyHistoryManager."
            )
        self._history_manager = value

    @property
    def conversation_name(self) -> "StrAttr | None":
        """The raw `conversation_name` attribute."""
        return self._conversation_name

    async def run_non_interactive_session(
        self, **kwargs: Unpack["SessionRunArgs"]
    ) -> object:
        """Run a non-interactive (one-shot) chat session.

        Arguments are keyword-only: they are named once, in `SessionRunArgs`.
        """
        return await self._running.run_non_interactive_session(**kwargs)

    async def run_interactive_session(
        self, **kwargs: Unpack["InteractiveSessionRunArgs"]
    ) -> object:
        """Run an interactive chat session with a UI.

        Arguments are keyword-only: they are named once, in `SessionRunArgs`.
        """
        return await self._running.run_interactive_session(**kwargs)

    def get_system_prompt(self, ctx: AnyContext) -> str:
        """Compose the full system prompt for this run."""
        return self._execution.get_system_prompt(ctx)

    async def teardown_interactive_resources(self) -> None:
        """Release process-global resources when an interactive chat ends."""
        await release_chat_resources(self)

    async def teardown_background_hooks(self) -> None:
        """Settle this run's detached (``async: true``) hooks."""
        await settle_background_hooks(self)

    def get_all_tools(self, ctx: AnyContext) -> "list[Tool | ToolFuncEither]":
        """Get all tools including those resolved from factories using parent context."""
        return self._execution.get_all_tools(ctx)

    def get_all_toolsets(self, ctx: AnyContext) -> "list[AbstractToolset[None]]":
        """Get all toolsets including those resolved from factories using parent context."""
        return self._execution.get_all_toolsets(ctx)

    def get_model(self, ctx: AnyContext) -> "str | Model":
        """Resolve the model to use for this run."""
        return self._execution.get_model(ctx)

    def get_ui_conversation_name(
        self, ui: "AnyUI", initial_conversation_name: str
    ) -> str:
        """Get the conversation name from the UI, or the initial name."""
        return self._execution.get_ui_conversation_name(ui, initial_conversation_name)

    async def _exec_action(self, ctx: AnyContext) -> object:
        if self._before_session is not None:
            self._before_session(ctx)
        return await self._execution.exec_action(ctx)
