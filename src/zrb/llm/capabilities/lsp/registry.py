"""The config registry: user overrides over the built-ins, and installed-server lookup."""

import os
import shutil
from pathlib import Path

from zrb.llm.capabilities.lsp.builtin_servers import LSP_SERVER_CONFIGS
from zrb.llm.capabilities.lsp.path_probe import find_names_on_path
from zrb.llm.capabilities.lsp.server_config import LSPServerConfig


class LSPServerConfigRegistry:
    """LSP server configs: built-in ``LSP_SERVER_CONFIGS`` plus user overrides.

    Use the module-level :data:`lsp_server_configs` instance.
    """

    def __init__(self) -> None:
        self._overrides: dict[str, LSPServerConfig] = {}
        self._detected: dict[str, str] | None = None

    def register(self, name: str, config: LSPServerConfig) -> None:
        """Register a user LSP server config, overriding any built-in of the same *name*."""
        self._overrides[name] = config
        self._detected = None

    def get(self, name: str) -> LSPServerConfig | None:
        """Get a config by name — user override wins over built-in."""
        if name in self._overrides:
            return self._overrides[name]
        return LSP_SERVER_CONFIGS.get(name)

    def all(self) -> dict[str, LSPServerConfig]:
        """All configs (merged built-in + user overrides)."""
        result = dict(LSP_SERVER_CONFIGS)
        result.update(self._overrides)
        return result

    def clear(self) -> None:
        """Drop all user-registered entries. Intended for tests."""
        self._overrides.clear()
        self._detected = None

    def invalidate_detection(self) -> None:
        """Forget the cached probe so the next ``detect()`` re-scans ``$PATH``.

        Call after installing a language server inside a live session.
        """
        self._detected = None

    def detect(self) -> dict[str, str]:
        """Map each installed LSP server's name to its executable path.

        Prefilters with one listing per ``$PATH`` directory (every ``which``
        miss walks all of ``$PATH``; this is on chat startup), then lets
        ``which`` decide executability. Cached until ``invalidate_detection()``
        or ``register()``.
        """
        if self._detected is None:
            self._detected = self._probe_installed_servers()
        # Copy so a caller's mutation cannot corrupt the cache.
        return dict(self._detected)

    def get_for_file(
        self, file_path: str, preferred_servers: list[str] | None = None
    ) -> LSPServerConfig | None:
        """The config matching *file_path*, trying *preferred_servers* first; else `None`."""
        available = self.detect()

        if preferred_servers:
            for name in preferred_servers:
                if name in available:
                    config = self.get(name)
                    if config and config.matches_file(file_path):
                        return config

        for name in available:
            config = self.get(name)
            if config and config.matches_file(file_path):
                return config

        return None

    def detect_language(self, file_path: str) -> str | None:
        """Detect programming language from file extension."""
        ext = Path(file_path).suffix.lower()
        for config in self.all().values():
            if ext in config.file_extensions:
                return config.language_id_for(file_path)
        return None

    def _probe_installed_servers(self) -> dict[str, str]:
        configs = self.all()
        candidates = find_names_on_path(
            {
                config.command[0]
                for config in configs.values()
                if not os.path.dirname(config.command[0])
            }
        )
        available = {}
        for name, config in configs.items():
            cmd = config.command[0]
            # A path-qualified command is outside any $PATH listing.
            if not os.path.dirname(cmd) and os.path.normcase(cmd) not in candidates:
                continue
            path = shutil.which(cmd)
            if path:
                available[name] = path
        return available


lsp_server_configs = LSPServerConfigRegistry()


def detect_available_lsp_servers() -> dict[str, str]:
    """Map each installed LSP server's name to its executable path."""
    return lsp_server_configs.detect()


def get_lsp_config_for_file(
    file_path: str, preferred_servers: list[str] | None = None
) -> LSPServerConfig | None:
    """:meth:`LSPServerConfigRegistry.get_for_file` on :data:`lsp_server_configs`."""
    return lsp_server_configs.get_for_file(file_path, preferred_servers)


def detect_language_from_file(file_path: str) -> str | None:
    """Detect programming language from file extension."""
    return lsp_server_configs.detect_language(file_path)
