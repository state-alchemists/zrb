"""The tool surface a built sub-agent gets: what is registered, held as given."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from zrb.llm.contracts.shared.tool_resolver import resolved_tool_name

if TYPE_CHECKING:
    from pydantic_ai import Tool
    from pydantic_ai.tools import ToolFuncEither
    from pydantic_ai.toolsets import AbstractToolset

    from zrb.context.any_context import AnyContext


class SubAgentManagerTools:
    """Registers tools, tool factories and toolsets, and hands them back.

    Nothing is resolved at append time: the appends are storage, and
    `SubAgentBuilding` reads the same four collections back out through the
    `*_overrides` accessors when it resolves what one agent is built with.
    """

    # Host-class contract: state owned by `SubAgentManager`.
    if TYPE_CHECKING:
        _tool_registry: dict[str, Callable | Tool]
        _tool_factories: list[
            Callable[
                [AnyContext],
                Tool | ToolFuncEither | list[Tool | ToolFuncEither],
            ]
        ]
        _toolsets: list[AbstractToolset[None]]
        _toolset_factories: list[Callable[[AnyContext], AbstractToolset[None]]]

    def append_tool(self, *tool: "Callable | Tool"):
        """Append tools."""
        for single_tool in tool:
            tool_name = resolved_tool_name(single_tool) or str(single_tool)
            self._tool_registry[tool_name] = single_tool

    def append_tool_factory(
        self,
        *factory: (
            "Callable[[AnyContext], Tool | ToolFuncEither | list[Tool | ToolFuncEither]]"
        ),
    ):
        """Append tool factories."""
        for single_factory in factory:
            self._tool_factories.append(single_factory)

    def append_toolset(self, *toolset: AbstractToolset[None]):
        """Append toolsets."""
        self._toolsets += list(toolset)

    def append_toolset_factory(
        self, *factory: Callable[[AnyContext], AbstractToolset[None]]
    ):
        """Append toolset factories."""
        self._toolset_factories += list(factory)

    @property
    def tool_registry_overrides(self) -> "dict[str, Callable | Tool]":
        """Tools registered via `append_tool`, before merging with the shared
        `tool_registry` — read by `SubAgentBuilding.get_tool_registry`."""
        return self._tool_registry

    @property
    def tool_factory_overrides(
        self,
    ) -> "list[Callable[[AnyContext], Tool | ToolFuncEither | list[Tool | ToolFuncEither]]]":
        """Tool factories registered via `append_tool_factory`."""
        return self._tool_factories

    @property
    def toolset_overrides(self) -> "list[AbstractToolset[None]]":
        """Toolsets registered via `append_toolset`."""
        return self._toolsets

    @property
    def toolset_factory_overrides(
        self,
    ) -> "list[Callable[[AnyContext], AbstractToolset[None]]]":
        """Toolset factories registered via `append_toolset_factory`."""
        return self._toolset_factories
