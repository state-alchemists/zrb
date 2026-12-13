"""What one language server is: its command, languages and file extensions."""

from dataclasses import dataclass
from pathlib import Path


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
