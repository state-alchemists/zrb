"""The definitions the manager holds, and resolving one by name."""

from __future__ import annotations

from typing import TYPE_CHECKING

from zrb.llm.orchestration.subagent.definition import SubAgentDefinition

if TYPE_CHECKING:
    from zrb.llm.orchestration.subagent.registry import SubAgentRegistry


class SubAgentManagerRoster:
    """The definition collection: what is registered, and what wins a collision.

    This part never scans. A scan writes its discovered layer into the same
    registry through `SubAgentManagerDiscovery`; a manual registration made here
    survives that scan and wins a name collision, a rule `SubAgentRegistry`
    keeps.
    """

    # Host-class contract: state owned by `SubAgentManager`, and the loading
    # trigger that belongs with discovery.
    if TYPE_CHECKING:
        _registry: SubAgentRegistry

        def _ensure_loaded(self) -> None: ...

    @property
    def registry(self) -> SubAgentRegistry:
        """The canonical definition collection this manager reads and writes."""
        return self._registry

    def add_agent(self, definition: SubAgentDefinition):
        """Manually register a sub-agent definition. Survives a later scan."""
        self._registry.add_agent(definition)

    def remove_agent(self, name: str) -> None:
        """Drop a sub-agent definition by name (manual and discovered)."""
        self._ensure_loaded()
        self._registry.remove_agent(name)

    def set_agents(self, agents):
        """Replace the whole definition collection with *agents*.

        *agents* may be a list of `SubAgentDefinition` or a deferred callable
        returning one. Like `add_agent`, this registration survives a later scan.
        """
        self._registry.set_agents(agents)

    def get_agents(self) -> list[SubAgentDefinition]:
        """Return all sub-agent definitions, loading lazily on first call."""
        self._ensure_loaded()
        return self._registry.get_agents()

    def get_agent_definition(self, name: str) -> SubAgentDefinition | None:
        """Look up a sub-agent definition, loading them first if needed.

        Matches the registry key, then falls back to matching an agent's own
        name or path. Returns None when nothing matches.
        """
        self._ensure_loaded()
        return self._registry.get_agent_definition(name)
