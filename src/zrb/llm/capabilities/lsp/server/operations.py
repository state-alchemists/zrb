"""Document-sync and query operations of ``LSPServer`` (its only host)."""

import asyncio
from typing import TYPE_CHECKING, Any

from zrb.config.config import CFG
from zrb.context.any_context import zrb_print
from zrb.llm.capabilities.lsp.configs import detect_language_from_file
from zrb.llm.capabilities.lsp.protocol import JSONRPCMessage, LSPServerError
from zrb.llm.capabilities.lsp.symbol_utils import collect_text_edits, uri_to_path

# Documents kept open at once; the oldest is closed beyond this.
_MAX_OPEN_FILES = 128


class LSPServerOperations:
    """Document/query operations for an LSP server."""

    if TYPE_CHECKING:
        # Provided by LSPServer.
        config: Any
        writer: "asyncio.StreamWriter | None"
        initialized: bool
        _diagnostics: dict[str, tuple[int | None, list[dict]]]
        _open_files: set[str]
        _versions: dict[str, int]
        _next_id: Any
        path_to_uri: Any
        _send_request_raw: Any
        _send_notification_raw: Any

    async def goto_definition(
        self, file_path: str, line: int, character: int
    ) -> list[dict] | None:
        """Go to definition for symbol at position."""
        if not self.initialized:
            return None
        await self._ensure_open(file_path)

        request = JSONRPCMessage.create_request(
            "textDocument/definition",
            {
                "textDocument": {"uri": self.path_to_uri(file_path)},
                "position": {"line": line, "character": character},
            },
            self._next_id(),
        )

        result = await self._send_request_raw(request)
        if result is None:
            return None

        if isinstance(result, list):
            return result
        elif isinstance(result, dict) and "uri" in result:
            return [result]
        return None

    async def find_references(
        self,
        file_path: str,
        line: int,
        character: int,
        include_declaration: bool = True,
    ) -> list[dict] | None:
        """Find all references to symbol at position."""
        if not self.initialized:
            return None
        await self._ensure_open(file_path)

        request = JSONRPCMessage.create_request(
            "textDocument/references",
            {
                "textDocument": {"uri": self.path_to_uri(file_path)},
                "position": {"line": line, "character": character},
                "context": {"includeDeclaration": include_declaration},
            },
            self._next_id(),
        )

        result = await self._send_request_raw(request)
        return result if isinstance(result, list) else None

    async def did_open_text_document(self, file_path: str) -> None:
        """Send ``textDocument/didOpen`` with the on-disk contents; idempotent."""
        if not self.initialized:
            return
        uri = self.path_to_uri(file_path)
        if uri in self._open_files:
            return
        try:
            with open(file_path, "r", encoding="utf-8") as f:
                text = f.read()
        except Exception:
            return
        language_id = (
            self.config.language_id_for(file_path)
            or detect_language_from_file(file_path)
            or "plaintext"
        )
        self._versions[uri] = 1
        notif = JSONRPCMessage.create_notification(
            "textDocument/didOpen",
            {
                "textDocument": {
                    "uri": uri,
                    "languageId": language_id,
                    "version": self._versions[uri],
                    "text": text,
                }
            },
        )
        await self._send_notification_raw(notif)
        self._open_files.add(uri)
        await self._close_excess_open_files()

    async def did_change_text_document(self, file_path: str) -> None:
        """Send ``textDocument/didChange`` as a full-document replacement.

        Opens the document instead if it was never opened.
        """
        if not self.initialized:
            return
        uri = self.path_to_uri(file_path)
        if uri not in self._open_files:
            await self.did_open_text_document(file_path)
            return
        try:
            with open(file_path, "r", encoding="utf-8") as f:
                text = f.read()
        except Exception:
            return
        self._versions[uri] = self._versions.get(uri, 1) + 1
        notif = JSONRPCMessage.create_notification(
            "textDocument/didChange",
            {
                "textDocument": {"uri": uri, "version": self._versions[uri]},
                "contentChanges": [{"text": text}],
            },
        )
        await self._send_notification_raw(notif)

    async def get_diagnostics(
        self, file_path: str, *, wait_for_publish: float = 1.5
    ) -> list[dict] | None:
        """Get diagnostics for a file.

        Syncs the file, waits up to ``wait_for_publish`` seconds for a push
        ``publishDiagnostics``, then falls back to LSP 3.17 pull diagnostics.
        """
        if not self.initialized:
            return None

        uri = self.path_to_uri(file_path)
        self._diagnostics.pop(uri, None)

        if uri in self._open_files:
            await self.did_change_text_document(file_path)
        else:
            await self.did_open_text_document(file_path)

        # Read after the sync so a publish for an older version is rejected.
        expected_version = self._versions.get(uri)

        published = await self._wait_for_published_diagnostics(
            uri, expected_version, wait_for_publish
        )
        if published is not None:
            return published
        return await self._pull_diagnostics(uri)

    async def document_symbols(self, file_path: str) -> list[dict] | None:
        """Get all symbols in a document."""
        if not self.initialized:
            return None
        await self._ensure_open(file_path)

        request = JSONRPCMessage.create_request(
            "textDocument/documentSymbol",
            {"textDocument": {"uri": self.path_to_uri(file_path)}},
            self._next_id(),
        )

        result = await self._send_request_raw(request)
        return result if isinstance(result, list) else None

    async def workspace_symbols(self, query: str = "") -> list[dict] | None:
        """Search for symbols across the workspace."""
        if not self.initialized:
            return None

        request = JSONRPCMessage.create_request(
            "workspace/symbol",
            {"query": query},
            self._next_id(),
        )

        result = await self._send_request_raw(request)
        return result if isinstance(result, list) else None

    async def hover(self, file_path: str, line: int, character: int) -> dict | None:
        """Get hover information at position."""
        if not self.initialized:
            return None
        await self._ensure_open(file_path)

        request = JSONRPCMessage.create_request(
            "textDocument/hover",
            {
                "textDocument": {"uri": self.path_to_uri(file_path)},
                "position": {"line": line, "character": character},
            },
            self._next_id(),
        )

        result = await self._send_request_raw(request)
        return result if isinstance(result, dict) else None

    async def rename(
        self,
        file_path: str,
        line: int,
        character: int,
        new_name: str,
        dry_run: bool = True,
    ) -> dict | None:
        """Rename a symbol."""
        if not self.initialized:
            return None
        await self._ensure_open(file_path)

        if not await self._is_rename_possible(file_path, line, character):
            return None

        request = JSONRPCMessage.create_request(
            "textDocument/rename",
            {
                "textDocument": {"uri": self.path_to_uri(file_path)},
                "position": {"line": line, "character": character},
                "newName": new_name,
            },
            self._next_id(),
        )

        result = await self._send_request_raw(request)
        if result and isinstance(result, dict):
            workspace_edit = result
            if dry_run:
                return workspace_edit
            applied = self._has_applied_workspace_edit(workspace_edit)
            return {**workspace_edit, "applied": applied}
        return None

    async def _wait_for_published_diagnostics(
        self, uri: str, expected_version: int | None, timeout: float
    ) -> list[dict] | None:
        deadline = asyncio.get_event_loop().time() + timeout
        while True:
            entry = self._diagnostics.get(uri)
            if entry is not None:
                published_version, diagnostics = entry
                if (
                    published_version is None
                    or expected_version is None
                    or published_version >= expected_version
                ):
                    return diagnostics
            if asyncio.get_event_loop().time() >= deadline:
                return None
            await asyncio.sleep(0.05)

    async def _pull_diagnostics(self, uri: str) -> list[dict] | None:
        request = JSONRPCMessage.create_request(
            "textDocument/diagnostic",
            {"textDocument": {"uri": uri}},
            self._next_id(),
        )
        try:
            result = await self._send_request_raw(request)
            if result and "items" in result:
                return result["items"]
            return result if isinstance(result, list) else None
        except LSPServerError:
            return None

    async def _is_rename_possible(
        self, file_path: str, line: int, character: int
    ) -> bool:
        request = JSONRPCMessage.create_request(
            "textDocument/prepareRename",
            {
                "textDocument": {"uri": self.path_to_uri(file_path)},
                "position": {"line": line, "character": character},
            },
            self._next_id(),
        )
        try:
            return await self._send_request_raw(request) is not None
        except LSPServerError:
            return True  # Server doesn't support prepareRename, continue anyway

    async def _close_excess_open_files(self) -> None:
        """Send ``didClose`` for the longest-open documents beyond the cap.

        `_versions` is in opening order, so its head is the oldest. A closed file
        is reopened by `_ensure_open` on its next query.
        """
        while len(self._open_files) > _MAX_OPEN_FILES and self._versions:
            uri = next(iter(self._versions))
            del self._versions[uri]
            self._open_files.discard(uri)
            self._diagnostics.pop(uri, None)
            notif = JSONRPCMessage.create_notification(
                "textDocument/didClose", {"textDocument": {"uri": uri}}
            )
            try:
                await self._send_notification_raw(notif)
            except OSError as e:
                CFG.LOGGER.debug(f"LSP didClose failed for {uri}: {e}")

    async def _ensure_open(self, file_path: str, *, wait_ready: float = 2.0) -> None:
        """Sync ``file_path`` to the server before a query.

        Most servers answer ``textDocument/*`` only for opened documents. On first
        open, wait up to ``wait_ready`` seconds for a ``publishDiagnostics`` as a
        proxy for the initial analysis finishing.
        """
        if not self.initialized or not self.writer:
            return
        uri = self.path_to_uri(file_path)
        first_open = uri not in self._open_files
        if first_open:
            await self.did_open_text_document(file_path)
            # did_open is a no-op when the file can't be read; nothing to wait on.
            if uri not in self._open_files:
                return
        else:
            await self.did_change_text_document(file_path)
        if not first_open or wait_ready <= 0:
            return
        deadline = asyncio.get_event_loop().time() + wait_ready
        while asyncio.get_event_loop().time() < deadline:
            if uri in self._diagnostics:
                return
            await asyncio.sleep(0.05)

    def _has_applied_workspace_edit(self, workspace_edit: dict) -> bool:
        """Apply an LSP ``WorkspaceEdit`` to disk; True only if every file was written."""
        edits_by_uri = collect_text_edits(workspace_edit)
        if not edits_by_uri:
            return False
        success = True
        for uri, edits in edits_by_uri.items():
            if not self._has_applied_text_edits(uri, edits):
                success = False
        return success

    def _has_applied_text_edits(self, uri: str, edits: list[dict]) -> bool:
        """Apply a list of LSP ``TextEdit``s to a single file."""
        path = uri_to_path(uri)
        try:
            with open(path, "r", encoding="utf-8") as f:
                lines = f.read().splitlines(keepends=True)
            offsets = self._line_start_offsets(lines)
            text = "".join(lines)
            # Apply from last edit to first so earlier offsets stay valid.
            for edit in sorted(
                edits,
                key=lambda e: self._range_to_offsets(e["range"], offsets)[0],
                reverse=True,
            ):
                start, end = self._range_to_offsets(edit["range"], offsets)
                text = text[:start] + edit.get("newText", "") + text[end:]
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
            return True
        except Exception as e:
            zrb_print(f"  LSP rename apply error for {uri}: {e}", plain=True)
            return False

    @staticmethod
    def _line_start_offsets(lines: list[str]) -> list[int]:
        """Character offset at the start of each line (plus a trailing entry)."""
        offsets = [0]
        for line in lines:
            offsets.append(offsets[-1] + len(line))
        return offsets

    @staticmethod
    def _range_to_offsets(rng: dict, offsets: list[int]) -> tuple[int, int]:
        """Convert an LSP ``Range`` to (start, end) character offsets."""

        def position_to_offset(pos: dict) -> int:
            line = pos.get("line", 0)
            character = pos.get("character", 0)
            base = offsets[min(line, len(offsets) - 1)]
            return base + character

        return position_to_offset(rng["start"]), position_to_offset(rng["end"])
