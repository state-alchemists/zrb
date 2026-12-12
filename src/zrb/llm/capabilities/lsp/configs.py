"""LSP server configuration registry and detection helpers."""

import os
import shutil
from dataclasses import dataclass
from pathlib import Path


def _names_on_path(wanted: set[str]) -> set[str]:
    """Which bare names in *wanted* plausibly exist on ``$PATH`` (normcase-d).

    A loose prefilter for ``shutil.which`` (``gopls`` matches ``gopls.exe``):
    a false positive costs one ``which`` call, a false negative hides a server.
    Searches where ``which`` would: unset ``$PATH`` means ``CS_PATH`` plus
    ``os.defpath``; ``PATH=""`` means nowhere (bpo-35755); an empty entry means
    the cwd. A listing error other than missing/not-a-dir returns every name.
    """
    search_path = os.environ.get("PATH")
    if search_path is None:
        try:
            configured_default = os.confstr("CS_PATH")
        except (AttributeError, ValueError):
            configured_default = None
        search_path = os.pathsep.join(
            dict.fromkeys(filter(None, (configured_default, os.defpath)))
        )
    if not search_path:
        return set()
    targets = {os.path.normcase(name) for name in wanted}
    found: set[str] = set()
    seen: set[str] = set()
    for entry in search_path.split(os.pathsep):
        directory = entry or os.curdir
        if directory in seen:
            continue
        seen.add(directory)
        try:
            names = os.listdir(directory)
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError:
            return targets
        for name in names:
            name = os.path.normcase(name)
            if name in targets:
                found.add(name)
                continue
            stem = os.path.splitext(name)[0]
            if stem in targets:
                found.add(stem)
    return found


@dataclass
class LSPServerConfig:
    """Configuration for an LSP server."""

    name: str
    command: list[str]
    language_ids: list[str]
    file_extensions: list[str]
    initialization_options: dict | None = None
    timeout: int = 30  # seconds

    def matches_file(self, file_path: str) -> bool:
        """Whether the file's extension is one this server declares."""
        ext = Path(file_path).suffix.lower()
        return ext in self.file_extensions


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
            configs = self.all()
            candidates = _names_on_path(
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
            self._detected = available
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
                return config.language_ids[0]
        return None


LSP_SERVER_CONFIGS: dict[str, LSPServerConfig] = {
    # Python servers
    "pyright": LSPServerConfig(
        name="pyright",
        command=["pyright-langserver", "--stdio"],
        language_ids=["python"],
        file_extensions=[".py", ".pyi", ".pyw"],
        initialization_options=None,
    ),
    "pylsp": LSPServerConfig(
        name="pylsp",
        command=["pylsp"],
        language_ids=["python"],
        file_extensions=[".py", ".pyi", ".pyw"],
        initialization_options=None,
    ),
    "jedi": LSPServerConfig(
        name="jedi-language-server",
        command=["jedi-language-server"],
        language_ids=["python"],
        file_extensions=[".py", ".pyi", ".pyw"],
    ),
    # Go
    "gopls": LSPServerConfig(
        name="gopls",
        command=["gopls", "serve"],
        language_ids=["go"],
        file_extensions=[".go"],
    ),
    # TypeScript/JavaScript
    "typescript-language-server": LSPServerConfig(
        name="typescript-language-server",
        command=["typescript-language-server", "--stdio"],
        language_ids=["typescript", "javascript", "typescriptreact", "javascriptreact"],
        file_extensions=[".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"],
    ),
    # Rust
    "rust-analyzer": LSPServerConfig(
        name="rust-analyzer",
        command=["rust-analyzer"],
        language_ids=["rust"],
        file_extensions=[".rs"],
    ),
    # C/C++
    "clangd": LSPServerConfig(
        name="clangd",
        command=["clangd"],
        language_ids=["c", "cpp"],
        file_extensions=[".c", ".cpp", ".cc", ".cxx", ".h", ".hpp", ".hxx"],
    ),
    # Ruby
    "ruby-lsp": LSPServerConfig(
        name="ruby-lsp",
        command=["ruby-lsp"],
        language_ids=["ruby"],
        file_extensions=[".rb", ".rake", ".gemspec"],
    ),
    "solargraph": LSPServerConfig(
        name="solargraph",
        command=["solargraph", "stdio"],
        language_ids=["ruby"],
        file_extensions=[".rb", ".rake", ".gemspec"],
    ),
    # Java
    "jdtls": LSPServerConfig(
        name="jdtls",
        command=["jdtls"],
        language_ids=["java"],
        file_extensions=[".java"],
    ),
    # PHP
    "intelephense": LSPServerConfig(
        name="intelephense",
        command=["intelephense", "--stdio"],
        language_ids=["php"],
        file_extensions=[".php", ".phtml", ".php3", ".php4", ".php5"],
    ),
    # C#
    "omnisharp": LSPServerConfig(
        name="omnisharp",
        command=["omnisharp", "-lsp"],
        language_ids=["csharp"],
        file_extensions=[".cs"],
    ),
    "csharp-ls": LSPServerConfig(
        name="csharp-ls",
        command=["csharp-ls", "--stdio"],
        language_ids=["csharp"],
        file_extensions=[".cs"],
    ),
    # Swift
    "sourcekit-lsp": LSPServerConfig(
        name="sourcekit-lsp",
        command=["sourcekit-lsp"],
        language_ids=["swift"],
        file_extensions=[".swift"],
    ),
    # Kotlin
    "kotlin-language-server": LSPServerConfig(
        name="kotlin-language-server",
        command=["kotlin-language-server"],
        language_ids=["kotlin"],
        file_extensions=[".kt", ".kts"],
    ),
    # Scala
    "metals": LSPServerConfig(
        name="metals",
        command=["metals"],
        language_ids=["scala"],
        file_extensions=[".scala", ".sc"],
    ),
    # Lua
    "lua-language-server": LSPServerConfig(
        name="lua-language-server",
        command=["lua-language-server"],
        language_ids=["lua"],
        file_extensions=[".lua"],
    ),
    # YAML
    "yaml-language-server": LSPServerConfig(
        name="yaml-language-server",
        command=["yaml-language-server", "--stdio"],
        language_ids=["yaml"],
        file_extensions=[".yaml", ".yml"],
    ),
    # JSON, HTML and CSS carry two entries each: the maintained binary from
    # vscode-langservers-extracted first, then the older *-languageserver
    # package a machine may still have instead. Registry order picks between
    # them, so the first entry listed for a language is the one used.
    # JSON
    "json-language-server": LSPServerConfig(
        name="vscode-json-language-server",
        command=["vscode-json-language-server", "--stdio"],
        language_ids=["json"],
        file_extensions=[".json", ".jsonc"],
    ),
    "json-language-server-legacy": LSPServerConfig(
        name="vscode-json-languageserver",
        command=["vscode-json-languageserver", "--stdio"],
        language_ids=["json"],
        file_extensions=[".json", ".jsonc"],
    ),
    # HTML
    "html-language-server": LSPServerConfig(
        name="vscode-html-language-server",
        command=["vscode-html-language-server", "--stdio"],
        language_ids=["html"],
        file_extensions=[".html", ".htm"],
    ),
    "html-language-server-legacy": LSPServerConfig(
        name="html-languageserver",
        command=["html-languageserver", "--stdio"],
        language_ids=["html"],
        file_extensions=[".html", ".htm"],
    ),
    # CSS
    "css-language-server": LSPServerConfig(
        name="vscode-css-language-server",
        command=["vscode-css-language-server", "--stdio"],
        language_ids=["css", "scss", "less"],
        file_extensions=[".css", ".scss", ".less"],
    ),
    "css-language-server-legacy": LSPServerConfig(
        name="css-languageserver",
        command=["css-languageserver", "--stdio"],
        language_ids=["css", "scss", "less"],
        file_extensions=[".css", ".scss", ".less"],
    ),
}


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
