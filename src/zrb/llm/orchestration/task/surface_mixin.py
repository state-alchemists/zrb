"""Shared configuration properties and stream-observer surface for LLM tasks."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from zrb.attr.type import BoolAttr, StrAttr, StrListAttr
from zrb.context.any_context import AnyContext
from zrb.llm.capabilities.history_manager.any_history_manager import AnyHistoryManager
from zrb.llm.contracts.config.model_resolver import require_model_hook
from zrb.llm.contracts.shared.stream_observer import StreamObserver
from zrb.llm.engine.agent import AnyToolConfirmation
from zrb.llm.orchestration.task.history_config import HistoryConfig

if TYPE_CHECKING:
    from zrb.llm.capabilities.permission import PermissionPolicyInput
    from zrb.llm.capabilities.sandbox import SandboxInput
    from zrb.llm.contracts.types import (
        AbstractToolset,
        Model,
        Tool,
        ToolFuncEither,
    )
    from zrb.llm.engine.agent.common import HistoryProcessor
    from zrb.llm.presentation.ui.any_ui import AnyUI


def remove_first(items: list, item: object) -> None:
    """Drop the first entry of *items* equal or identical to *item*; no-op if absent."""
    for index, existing in enumerate(items):
        if existing is item or existing == item:
            del items[index]
            return


class LLMTaskSurfaceMixin:
    """Reusable property and stream-observer surface shared by `LLMTask` and `LLMChatTask`."""

    @property
    def custom_model_names(self) -> StrListAttr | None:
        """Extra model names offered by the model picker, beyond detected ones."""
        return self._custom_model_names

    @custom_model_names.setter
    def custom_model_names(self, value: StrListAttr | None) -> None:
        self._custom_model_names = value

    @property
    def permissions(self) -> "PermissionPolicyInput":
        """Policy bounding which files and commands the agent's tools may touch."""
        return self._permissions

    @permissions.setter
    def permissions(self, value: "PermissionPolicyInput") -> None:
        self._permissions = value

    @property
    def sandbox(self) -> "SandboxInput | BoolAttr":
        """Whether, and how, tool calls run inside a sandbox."""
        return self._sandbox

    @sandbox.setter
    def sandbox(self, value: "SandboxInput | BoolAttr") -> None:
        self._sandbox = value

    @property
    def history_config(self) -> HistoryConfig:
        """The history knobs as a `HistoryConfig`, recomputed on each read."""
        return HistoryConfig(
            history_manager=self._history_manager,
            conversation_name=self._conversation_name,
        )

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
        self._model_getter = require_model_hook(
            value, f"{self._surface_owner_name}.model_getter"
        )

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
        self._model_renderer = require_model_hook(
            value, f"{self._surface_owner_name}.model_renderer"
        )

    @property
    def tool_confirmation(self) -> AnyToolConfirmation:
        """Policy deciding which tool calls need approval."""
        return self._tool_confirmation

    @property
    def tools(self) -> "list[Tool | ToolFuncEither]":
        """Tools registered directly (not via a factory)."""
        return self._tools

    @property
    def toolsets(self) -> "list[AbstractToolset[None]]":
        """Toolsets registered directly (not via a factory)."""
        return self._toolsets

    @property
    def tool_factories(
        self,
    ) -> "list[Callable[[AnyContext], Tool | ToolFuncEither | list[Tool | ToolFuncEither]]]":
        """Factories building tools per run, from the task context."""
        return self._tool_factories

    @property
    def toolset_factories(
        self,
    ) -> "list[Callable[[AnyContext], AbstractToolset[None]]]":
        """Factories building toolsets per run, from the task context."""
        return self._toolset_factories

    @property
    def history_processors(self) -> "list[HistoryProcessor]":
        """Processors rewriting conversation history before each request."""
        return self._history_processors

    @property
    def uis(self) -> "list[AnyUI]":
        """Every currently attached UI."""
        return self._uis

    @property
    def stream_observers(self) -> list[StreamObserver]:
        """Callables seeing every event a run streams."""
        return self._stream_observers

    def append_stream_observer(self, *observer: StreamObserver) -> None:
        """Add observers after those already registered."""
        self._stream_observers += list(observer)

    def prepend_stream_observer(self, *observer: StreamObserver) -> None:
        """Add observers before those already registered."""
        self._stream_observers[0:0] = observer

    def set_stream_observers(self, observers: list[StreamObserver]) -> None:
        """Replace the stream observers with a copy of *observers*."""
        self._stream_observers = list(observers)

    def remove_stream_observer(self, observer: StreamObserver) -> None:
        """Drop *observer*. A no-op if it is not registered."""
        remove_first(self._stream_observers, observer)

    def _init_llm_surface(
        self,
        *,
        owner_name: str,
        tools: "list[Tool | ToolFuncEither] | None",
        toolsets: "list[AbstractToolset[None]] | None",
        tool_factories: "list[Callable[[AnyContext], Tool | ToolFuncEither | list[Tool | ToolFuncEither]]] | None",
        toolset_factories: "list[Callable[[AnyContext], AbstractToolset[None]]] | None",
        history_processors: "list[HistoryProcessor] | None",
        uis: "list[AnyUI]",
        tool_confirmation: AnyToolConfirmation,
        permissions: "PermissionPolicyInput",
        sandbox: "SandboxInput | BoolAttr",
        custom_model_names: StrListAttr | None,
        conversation_name: StrAttr | None,
        history_manager: AnyHistoryManager | None,
        model_getter: "Callable[[str | Model | None], str | Model | None] | None",
        model_renderer: "Callable[[str | Model | None], str | Model | None] | None",
    ) -> None:
        self._surface_owner_name = owner_name
        self._tools: list[Tool | ToolFuncEither] = tools or []
        self._toolsets: list[AbstractToolset[None]] = toolsets or []
        self._tool_factories: list[
            Callable[[AnyContext], Tool | ToolFuncEither | list[Tool | ToolFuncEither]]
        ] = (tool_factories or [])
        self._toolset_factories: list[Callable[[AnyContext], AbstractToolset[None]]] = (
            toolset_factories or []
        )
        self._history_processors: list[HistoryProcessor] = history_processors or []
        self._stream_observers: list[StreamObserver] = []
        self._uis: list[AnyUI] = uis
        self._tool_confirmation = tool_confirmation
        self._permissions = permissions
        self._sandbox = sandbox
        self._custom_model_names = custom_model_names
        self._conversation_name = conversation_name
        self._history_manager = history_manager
        self._model_getter = model_getter
        self._model_renderer = model_renderer
