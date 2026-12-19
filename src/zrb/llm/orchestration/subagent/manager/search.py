"""Search-directory discovery for ``SubAgentManager``."""

from __future__ import annotations

from pathlib import Path

from zrb.config.config import CFG
from zrb.util.dir_search import (
    BUILTIN_PLUGIN_DIR,
    get_upward_dirs,
    scan_plugin_dirs,
    split_config_dir_patterns,
)


class SubAgentManagerSearch:
    """Builds the search-directory list for the loading collaborator."""

    def get_search_directories(self, root_dir: str) -> list[str | Path]:
        """All agent search directories in priority order (low → high): a
        later directory overrides an earlier one on a name collision.

        1. Core builtin agents (always included, lowest priority)
        2. Optional builtin agents (gated by ``LLM_BUILTIN_AGENTS_ENABLED``)
        3. User home (``~/.claude/``, ``~/.zrb/``, …)
        4. Project traversal (filesystem root → cwd)
        5. Plugins from ``LLM_PLUGIN_DIRS``
        6. ``LLM_BASE_SEARCH_DIRS``
        7. ``LLM_EXTRA_AGENT_DIRS``
        8. ``root_dir`` (recursive scan target)
        """
        search_dirs: list[str | Path] = []
        home = Path.home()
        names, roots = split_config_dir_patterns(CFG.LLM_CONFIG_DIR_NAMES)

        _append_if_dir(BUILTIN_PLUGIN_DIR / "core_agents", search_dirs)

        if CFG.LLM_BUILTIN_AGENTS_ENABLED:
            _append_if_dir(BUILTIN_PLUGIN_DIR / "agents", search_dirs)

        if CFG.LLM_SEARCH_HOME_ENABLED:
            for config_root in [home / name for name in names] + roots:
                self._add_agents_from_root(config_root, search_dirs)

        if CFG.LLM_SEARCH_PROJECT_ENABLED:
            # An absolute root belongs to the home tier only: repeated here it
            # would outrank the project's own agents on a name collision.
            for project_dir in get_upward_dirs(root_dir):
                for name in names:
                    self._add_agents_from_root(project_dir / name, search_dirs)

        self._add_configured_plugin_dirs(search_dirs)

        for root_str in CFG.LLM_BASE_SEARCH_DIRS:
            self._add_agents_from_root(Path(root_str), search_dirs)

        for dir_str in CFG.LLM_EXTRA_AGENT_DIRS:
            _append_if_dir(Path(dir_str), search_dirs)

        search_dirs.append(Path(root_dir))
        return search_dirs

    def _add_configured_plugin_dirs(self, search_dirs: list[str | Path]) -> None:
        for plugin_path_str in CFG.LLM_PLUGIN_DIRS:
            plugin_path = Path(plugin_path_str)
            if plugin_path.exists() and plugin_path.is_dir():
                for plugin_dir in scan_plugin_dirs(plugin_path):
                    _append_if_dir(plugin_dir / "agents", search_dirs)

    def _add_agents_from_root(self, root: Path, search_dirs: list[str | Path]) -> None:
        """Append ``root/agents`` and any ``root/plugins/*/agents`` to *search_dirs*."""
        if not (root.exists() and root.is_dir()):
            return
        _append_if_dir(root / "agents", search_dirs)
        plugins_dir = root / "plugins"
        if plugins_dir.exists() and plugins_dir.is_dir():
            for plugin_dir in scan_plugin_dirs(plugins_dir):
                _append_if_dir(plugin_dir / "agents", search_dirs)


def _append_if_dir(path: Path, search_dirs: list[str | Path]) -> None:
    """Append *path* to *search_dirs* if it exists and is a directory."""
    if path.exists() and path.is_dir():
        search_dirs.append(path)
