"""The sub-agent manager: what a caller holds, and what it forwards to.

`SubAgentManager` is assembled from the parts beside it — `discovery` finds
definitions and decides when to look again, `roster` holds what it found,
`tools` keeps the tool surface a built agent gets. What stays here is
construction, and the building surface: `create_agent`, `create_llm_chat_task`
and `resolve_agent_build` forward to `SubAgentBuilding`, which owns the work.
`sub_agent_manager` is the instance every caller shares, wired to the shared
tool registry and the delegation seam at the bottom of this module.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, cast

from zrb.context.any_context import AnyContext
from zrb.llm.contracts.shared.delegation_api import register_subagent_manager
from zrb.llm.orchestration.common_tools import apply_common_tools
from zrb.llm.orchestration.subagent.building import SubAgentBuilding
from zrb.llm.orchestration.subagent.definition import SubAgentDefinition
from zrb.llm.orchestration.subagent.manager.discovery import SubAgentManagerDiscovery
from zrb.llm.orchestration.subagent.manager.loading import SubAgentManagerLoading
from zrb.llm.orchestration.subagent.manager.roster import SubAgentManagerRoster
from zrb.llm.orchestration.subagent.manager.search import SubAgentManagerSearch
from zrb.llm.orchestration.subagent.manager.tools import SubAgentManagerTools
from zrb.llm.orchestration.subagent.registry import SubAgentRegistry, sub_agent_registry
from zrb.util.asset_scanner import IGNORE_DIRS

if TYPE_CHECKING:
    from typing import Any

    from pydantic_ai import Agent, Tool
    from pydantic_ai.tools import ToolFuncEither
    from pydantic_ai.toolsets import AbstractToolset

    from zrb.llm.contracts.shared.delegation_api import SubAgentManagerAPI
    from zrb.llm.orchestration.task.chat.task import LLMChatTask


class SubAgentManager(
    SubAgentManagerDiscovery,
    SubAgentManagerRoster,
    SubAgentManagerTools,
):
    def __init__(
        self,
        tool_registry: "dict[str, Callable | Tool] | None" = None,
        scan_root: str = ".",
        search_dirs: list[str | Path] | None = None,
        max_depth: int = 1,
        ignore_dirs: list[str] | None = None,
        registry: SubAgentRegistry | None = None,
    ):
        """Discover sub-agents and build agents from their definitions.

        Args:
            tool_registry: Tools available to sub-agents.
            scan_root: Project-level scan root.
            search_dirs: Explicit scan directories.
            max_depth: Maximum scan depth.
            ignore_dirs: Directory names to skip.
            registry: Definition registry; created when omitted.
        """
        self._registry = registry if registry is not None else SubAgentRegistry()
        self._tool_registry = tool_registry if tool_registry is not None else {}
        self._tool_factories: list[
            Callable[
                [AnyContext],
                Tool | ToolFuncEither | list[Tool | ToolFuncEither],
            ]
        ] = []
        self._toolsets: list[AbstractToolset[None]] = []
        self._toolset_factories: list[Callable[[AnyContext], AbstractToolset[None]]] = (
            []
        )
        self._scan_root = scan_root
        self._search_dirs = search_dirs
        self._max_depth = max_depth
        self._scanned_agents: dict[str, SubAgentDefinition] = {}
        self._ignore_dirs = IGNORE_DIRS if ignore_dirs is None else ignore_dirs
        self._loaded: bool = False
        self._loading = SubAgentManagerLoading(
            ignore_dirs=self._ignore_dirs, agents=self._scanned_agents
        )
        self._search = SubAgentManagerSearch()
        self._building = SubAgentBuilding(self)

    def create_agent(
        self, name: str, ctx: AnyContext | None = None, yolo: bool | None = None
    ) -> "Agent[None, Any] | None":
        """Build a ready-to-run pydantic-ai agent from a sub-agent definition.

        See `SubAgentBuilding.create_agent`.
        """
        return self._building.create_agent(name, ctx, yolo)

    def create_llm_chat_task(
        self, name: str, ctx: AnyContext | None = None
    ) -> "LLMChatTask | None":
        """Build an `LLMChatTask` driven by this sub-agent's persona.

        See `SubAgentBuilding.create_llm_chat_task`.
        """
        return self._building.create_llm_chat_task(name, ctx)

    def resolve_agent_build(
        self,
        definition: SubAgentDefinition,
        ctx: AnyContext | None,
        yolo: bool | None,
    ):
        """Shared resolution logic behind `create_agent`/`create_llm_chat_task`.

        See `SubAgentBuilding.resolve_agent_build`. Public — the CLI TUI's
        persona-swap-on-`/load` calls it directly, outside
        this module, to mutate a running task's persona in place.
        """
        return self._building.resolve_agent_build(definition, ctx, yolo)

    def get_tool_registry(self) -> "dict[str, Callable | Tool]":
        """Static tools keyed by name, including the shared zrb tools.

        See `SubAgentBuilding.get_tool_registry`.
        """
        return self._building.get_tool_registry()

    def get_tool_factories(
        self,
    ) -> "list[Callable[[AnyContext], Tool | ToolFuncEither | list[Tool | ToolFuncEither]]]":
        """Config-gated tool factories (memory, plan-mode, skill, ...).

        See `SubAgentBuilding.get_tool_factories`.
        """
        return self._building.get_tool_factories()

    def get_all_toolsets(self, ctx: AnyContext) -> "list[AbstractToolset[None]]":
        """All toolsets including those resolved from factories.

        See `SubAgentBuilding.get_all_toolsets`.
        """
        return self._building.get_all_toolsets(ctx)


sub_agent_manager = SubAgentManager(registry=sub_agent_registry)

# Give the singleton the shared zrb-shipped tool surface. The provider appends
# are pure storage; nothing resolves (and the transitively-imported
# `pydantic_ai` does not load) until the first agent build.
apply_common_tools(sub_agent_manager)

# Register for layer-0 callers (tools) without importing this module directly.
register_subagent_manager(cast("SubAgentManagerAPI", sub_agent_manager))
