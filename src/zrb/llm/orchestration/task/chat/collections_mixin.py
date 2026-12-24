"""Collections `LLMChatTask` owns: UIs, tools, hooks, policies, triggers and commands.

Each collection has a read accessor and `append_`/`prepend_`/`set_`/`remove_`
mutators. The tool, toolset, history-processor and UI lists come from
`LLMTaskSurfaceMixin`; the rest are seeded here.
"""

from __future__ import annotations

from collections.abc import AsyncIterable, Callable
from typing import TYPE_CHECKING, Any

from zrb.context.any_context import AnyContext
from zrb.llm.capabilities.hook.manager import HookManager
from zrb.llm.capabilities.tool_call import (
    ArgumentFormatter,
    ResponseHandler,
    ToolPolicy,
    replace_in_file_formatter,
    shell_formatter,
    write_file_formatter,
)
from zrb.llm.orchestration.custom_command.any_custom_command import AnyCustomCommand
from zrb.llm.orchestration.task.surface_mixin import LLMTaskSurfaceMixin, remove_first

if TYPE_CHECKING:
    from zrb.llm.capabilities.approval.any_approval_channel import AnyApprovalChannel
    from zrb.llm.contracts.types import AbstractCapability  # noqa: F401
    from zrb.llm.contracts.types import AbstractToolset, Tool, ToolFuncEither
    from zrb.llm.engine.agent.common import HistoryProcessor
    from zrb.llm.presentation.ui.any_ui import AnyUI

#: Builds pydantic-ai capabilities for one run from the task context; an
#: empty list adds none.
CapabilityFactory = Callable[
    [AnyContext], "AbstractCapability[None] | list[AbstractCapability[None]]"
]


class ChatCollectionsMixin(LLMTaskSurfaceMixin):
    """The collections of an `LLMChatTask`, with their accessors and mutators.

    Holds only state `_init_chat_collections` and `LLMTaskSurfaceMixin` set, so
    it reads nothing from the task it is mixed into.
    """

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

    def append_ui_factory(self, factory: "Callable[..., AnyUI]") -> None:
        """Append a factory building a UI once the run's context is known."""
        self._ui_factories.append(factory)

    def prepend_ui_factory(self, factory: "Callable[..., AnyUI]") -> None:
        """Add *factory* ahead of those already registered."""
        self._ui_factories.insert(0, factory)

    def remove_ui_factory(self, factory: "Callable[..., AnyUI]") -> None:
        """Drop *factory*. A no-op if it is not registered."""
        remove_first(self._ui_factories, factory)

    def append_approval_channel(self, channel: "AnyApprovalChannel") -> None:
        """Append an approval channel to the list."""
        self._approval_channels.append(channel)

    def prepend_approval_channel(self, channel: "AnyApprovalChannel") -> None:
        """Add *channel* ahead of those already registered."""
        self._approval_channels.insert(0, channel)

    def remove_approval_channel(self, channel: "AnyApprovalChannel") -> None:
        """Drop *channel*. A no-op if it is not registered."""
        remove_first(self._approval_channels, channel)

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

    def append_hook_factory(self, *factory: Callable[[HookManager], None]) -> None:
        """Add factories registering hooks on this task's hook manager."""
        self._hook_factories += list(factory)

    def prepend_hook_factory(self, *factory: Callable[[HookManager], None]) -> None:
        """Add hook factories ahead of those already registered."""
        self._hook_factories[0:0] = factory

    def set_hook_factories(
        self, factories: list[Callable[[HookManager], None]]
    ) -> None:
        """Replace the hook-factory list wholesale."""
        self._hook_factories = list(factories)

    def remove_hook_factory(self, factory: Callable[[HookManager], None]) -> None:
        """Drop *factory*. A no-op if it is not registered."""
        remove_first(self._hook_factories, factory)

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

    def append_response_handler(self, *handler: ResponseHandler) -> None:
        """Add handlers after those already registered."""
        self._response_handlers += list(handler)

    def prepend_response_handler(self, *handler: ResponseHandler) -> None:
        """Add handlers interpreting the user's answer to a tool-approval prompt."""
        self._response_handlers = list(handler) + self._response_handlers

    def set_response_handlers(self, handlers: list[ResponseHandler]) -> None:
        """Replace the response-handler list wholesale."""
        self._response_handlers = list(handlers)

    def remove_response_handler(self, handler: ResponseHandler) -> None:
        """Drop *handler*. A no-op if it is not registered."""
        remove_first(self._response_handlers, handler)

    def append_tool_policy(self, *policy: ToolPolicy) -> None:
        """Add policies after those already registered."""
        self._tool_policies += list(policy)

    def prepend_tool_policy(self, *policy: ToolPolicy) -> None:
        """Add policies deciding whether a tool call is allowed, denied, or confirmed."""
        self._tool_policies = list(policy) + self._tool_policies

    def set_tool_policies(self, policies: list[ToolPolicy]) -> None:
        """Replace the tool-policy list wholesale."""
        self._tool_policies = list(policies)

    def remove_tool_policy(self, policy: ToolPolicy) -> None:
        """Drop *policy*. A no-op if it is not registered."""
        remove_first(self._tool_policies, policy)

    def append_argument_formatter(self, *formatter: ArgumentFormatter) -> None:
        """Add formatters after those already registered."""
        self._argument_formatters += list(formatter)

    def prepend_argument_formatter(self, *formatter: ArgumentFormatter) -> None:
        """Add formatters controlling how a tool call's arguments are displayed."""
        self._argument_formatters = list(formatter) + self._argument_formatters

    def set_argument_formatters(self, formatters: list[ArgumentFormatter]) -> None:
        """Replace the argument-formatter list wholesale."""
        self._argument_formatters = list(formatters)

    def remove_argument_formatter(self, formatter: ArgumentFormatter) -> None:
        """Drop *formatter*. A no-op if it is not registered."""
        remove_first(self._argument_formatters, formatter)

    def append_trigger(self, *trigger: Callable[[], AsyncIterable[object]]) -> None:
        """Add sources that feed messages into the chat loop unprompted."""
        self._triggers += trigger

    def prepend_trigger(self, *trigger: Callable[[], AsyncIterable[object]]) -> None:
        """Add triggers ahead of those already registered."""
        self._triggers[0:0] = trigger

    def set_triggers(self, triggers: list[Callable[[], AsyncIterable[object]]]) -> None:
        """Replace the trigger list wholesale."""
        self._triggers = list(triggers)

    def remove_trigger(self, trigger: Callable[[], AsyncIterable[object]]) -> None:
        """Drop *trigger*. A no-op if it is not registered."""
        remove_first(self._triggers, trigger)

    def append_custom_command(
        self,
        *custom_command: (
            AnyCustomCommand | Callable[[], AnyCustomCommand | list[AnyCustomCommand]]
        ),
    ) -> None:
        """Add slash commands available inside the chat session."""
        self._custom_commands += list(custom_command)

    def prepend_custom_command(
        self,
        *custom_command: (
            AnyCustomCommand | Callable[[], AnyCustomCommand | list[AnyCustomCommand]]
        ),
    ) -> None:
        """Add custom commands ahead of those already registered."""
        self._custom_commands[0:0] = custom_command

    def set_custom_commands(
        self,
        custom_commands: "list[AnyCustomCommand | Callable[[], AnyCustomCommand | list[AnyCustomCommand]]]",
    ) -> None:
        """Replace the custom-command list wholesale."""
        self._custom_commands = list(custom_commands)

    def remove_custom_command(
        self,
        custom_command: (
            AnyCustomCommand | Callable[[], AnyCustomCommand | list[AnyCustomCommand]]
        ),
    ) -> None:
        """Drop *custom_command*. A no-op if it is not registered."""
        remove_first(self._custom_commands, custom_command)

    @property
    def ui_factories(self) -> "list[Callable[..., AnyUI]]":
        """Factories that build this task's UI backends, in order."""
        return self._ui_factories

    @ui_factories.setter
    def ui_factories(self, value: "list[Callable[..., AnyUI]]") -> None:
        """Set the UI factories."""
        self._ui_factories = value

    @property
    def approval_channels(self) -> "list[AnyApprovalChannel]":
        """Channels that ask a human to approve a call, in order."""
        return self._approval_channels

    @approval_channels.setter
    def approval_channels(self, value: "list[AnyApprovalChannel]") -> None:
        """Set the approval channels."""
        self._approval_channels = value

    @property
    def capability_factories(self) -> "list[CapabilityFactory]":
        """Factories building capabilities per run, from the task context."""
        return self._capability_factories

    def append_capability_factory(self, *factory: "CapabilityFactory") -> None:
        """Add factories building capabilities per run, from the task context.
        One returning an empty list adds none to that run."""
        self._capability_factories += list(factory)

    def prepend_capability_factory(self, *factory: "CapabilityFactory") -> None:
        """Add capability factories ahead of those already registered."""
        self._capability_factories[0:0] = factory

    def set_capability_factories(self, factories: "list[CapabilityFactory]") -> None:
        """Replace the capability-factory list wholesale."""
        self._capability_factories = list(factories)

    def remove_capability_factory(self, factory: "CapabilityFactory") -> None:
        """Drop *factory*. A no-op if it is not registered."""
        remove_first(self._capability_factories, factory)

    @property
    def hook_factories(self) -> list[Callable[[HookManager], None]]:
        """Factories registering hooks on the run's `HookManager`."""
        return self._hook_factories

    @property
    def response_handlers(self) -> list[ResponseHandler]:
        """Handlers interpreting the user's answer to a tool-approval prompt."""
        return self._response_handlers

    @property
    def tool_policies(self) -> list[ToolPolicy]:
        """Policies deciding whether a tool call is allowed, denied, or confirmed."""
        return self._tool_policies

    @property
    def argument_formatters(self) -> list[ArgumentFormatter]:
        """Formatters controlling how a tool call's arguments are displayed."""
        return self._argument_formatters

    @property
    def triggers(self) -> "list[Callable[[], AsyncIterable[object]]]":
        """Sources feeding unprompted messages into the chat loop."""
        return self._triggers

    @property
    def custom_commands(
        self,
    ) -> "list[AnyCustomCommand | Callable[[], AnyCustomCommand | list[AnyCustomCommand]]]":
        """Extra slash commands available inside the chat session."""
        return self._custom_commands

    def _init_chat_collections(
        self,
        *,
        ui_factory: "Callable[..., Any] | None",
        approval_channel: "AnyApprovalChannel | None",
        custom_commands: "list[AnyCustomCommand | Callable[[], AnyCustomCommand | list[AnyCustomCommand]]] | None",
        triggers: "list[Callable[[], AsyncIterable[object]]] | None",
        response_handlers: list[ResponseHandler] | None,
        tool_policies: list[ToolPolicy] | None,
        argument_formatters: list[ArgumentFormatter] | None,
    ) -> None:
        self._ui_factories: list[Callable[..., "AnyUI"]] = (
            [ui_factory] if ui_factory is not None else []
        )
        self._approval_channels: list["AnyApprovalChannel"] = (
            [approval_channel] if approval_channel is not None else []
        )
        self._hook_factories: list[Callable[[HookManager], None]] = []
        self._capability_factories: list[CapabilityFactory] = []
        self._custom_commands = custom_commands or []
        self._triggers = triggers or []
        self._response_handlers = response_handlers or []
        self._tool_policies = tool_policies or []
        self._argument_formatters = (argument_formatters or []) + [
            replace_in_file_formatter,
            shell_formatter,
            write_file_formatter,
        ]
