"""Finding sub-agent definitions: where to look, and when to look again."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from zrb.llm.orchestration.subagent.definition import SubAgentDefinition

if TYPE_CHECKING:
    from zrb.llm.orchestration.subagent.manager.loading import SubAgentManagerLoading
    from zrb.llm.orchestration.subagent.manager.search import SubAgentManagerSearch
    from zrb.llm.orchestration.subagent.registry import SubAgentRegistry


class SubAgentManagerDiscovery:
    """Scans the search directories, lazily and on demand.

    Which directories, and in what order, belongs to `SubAgentManagerSearch`;
    parsing one file belongs to `SubAgentManagerLoading`. This part decides when
    either runs, and what a scan does to the definitions the host manager holds.
    """

    # Host-class contract: state owned by `SubAgentManager`.
    if TYPE_CHECKING:
        _registry: SubAgentRegistry
        _search: SubAgentManagerSearch
        _loading: SubAgentManagerLoading
        _scan_root: str
        _search_dirs: list[str | Path] | None
        _max_depth: int
        _scanned_agents: dict[str, SubAgentDefinition]
        _loaded: bool

        def get_agents(self) -> list[SubAgentDefinition]: ...

    @property
    def scan_root(self) -> str:
        """Directory the project-level search starts from, and the recursive
        scan target — not to be confused with `search_dirs`."""
        return self._scan_root

    @scan_root.setter
    def scan_root(self, value: str) -> None:
        self._scan_root = value

    def reload(self):
        """Force re-scan agents. Use after CFG changes or agent file updates.

        Manual registrations survive; only the discovered layer is refreshed.
        """
        self._loaded = False
        self._registry.clear_discovered()
        self._ensure_loaded()

    @property
    def search_dirs(self) -> list[str | Path]:
        """Directories scanned for sub-agent definitions, in priority order.

        The explicit override passed at construction (or set here), or the
        computed defaults when none was given. See
        `SubAgentManagerSearch.get_search_directories` for the full order.
        """
        if self._search_dirs is not None:
            return list(self._search_dirs)
        return self._search.get_search_directories(self._scan_root)

    @search_dirs.setter
    def search_dirs(self, value: list[str | Path] | None) -> None:
        self._search_dirs = value
        self._loaded = False

    def scan(
        self, search_dirs: list[str | Path] | None = None
    ) -> list[SubAgentDefinition]:
        """Scan default and provided directories. Doesn't clear manual registrations.

        Manually-registered definitions are kept; a manual registration wins a
        name collision with a discovered one.
        """
        target_search_dirs = (
            search_dirs if search_dirs is not None else self.search_dirs
        )
        self._scanned_agents.clear()
        for search_dir in target_search_dirs:
            self._loading.scan_dir(Path(search_dir), max_depth=self._max_depth)
        self._registry.set_discovered(list(self._scanned_agents.values()))
        self._loaded = True
        return self.get_agents()

    def _ensure_loaded(self):
        """Lazy load agents on first access. No-op if already loaded."""
        if not self._loaded:
            self._scan_and_load()
            self._loaded = True

    def _scan_and_load(self):
        """Internal: scan filesystem and load agents without resetting existing ones."""
        self._scanned_agents.clear()
        for search_dir in self.search_dirs:
            self._loading.scan_dir(Path(search_dir), max_depth=self._max_depth)
        self._registry.set_discovered(list(self._scanned_agents.values()))
