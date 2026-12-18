"""What one language server is: its command, languages and file extensions."""

from dataclasses import dataclass
from pathlib import Path

# The LSP specification's language identifiers for extensions where one server
# covers several languages. A server parses a file by the `languageId` it was
# opened with, not by its name, so `.jsx` opened as `typescript` has no JSX.
_LANGUAGE_IDS_BY_EXTENSION = {
    ".ts": "typescript",
    ".mts": "typescript",
    ".cts": "typescript",
    ".tsx": "typescriptreact",
    ".js": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".jsx": "javascriptreact",
    ".c": "c",
    ".h": "c",
    ".cpp": "cpp",
    ".cc": "cpp",
    ".cxx": "cpp",
    ".hpp": "cpp",
    ".hxx": "cpp",
}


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

    def language_id_for(self, file_path: str) -> str | None:
        """The `languageId` to open *file_path* with, or None if none is declared.

        The extension's own identifier when this server declares it, else the
        server's first: a config naming one language keeps its single answer.
        """
        ext = Path(file_path).suffix.lower()
        language_id = _LANGUAGE_IDS_BY_EXTENSION.get(ext)
        if language_id in self.language_ids:
            return language_id
        return self.language_ids[0] if self.language_ids else None
