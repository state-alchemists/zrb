"""Stateless helpers used by `LSPManager` to format symbols and parse URIs."""

from __future__ import annotations

import re
from urllib.parse import unquote, urlparse

from zrb.llm.capabilities.lsp.protocol import SymbolKind


def uri_to_path(uri: str) -> str:
    """Convert a `file://` URI to a filesystem path. Pass-through otherwise."""
    if not uri.startswith("file://"):
        return uri
    path = unquote(urlparse(uri).path)
    # Windows: "file:///D:/x.py" parses to "/D:/x.py"; drop the leading slash.
    if re.match(r"^/[A-Za-z]:", path):
        return path[1:]
    return path


def collect_text_edits(workspace_edit: dict) -> dict[str, list[dict]]:
    """Normalize a WorkspaceEdit into {uri: [TextEdit]}.

    `documentChanges` wins when non-empty; the spec says a client must not also
    apply `changes`, which would repeat every edit.
    """
    edits_by_uri: dict[str, list[dict]] = {}
    document_changes = workspace_edit.get("documentChanges")
    if isinstance(document_changes, list) and document_changes:
        for doc_edit in document_changes:
            if not isinstance(doc_edit, dict):
                continue
            uri = (doc_edit.get("textDocument") or {}).get("uri")
            edits = doc_edit.get("edits")
            if uri and isinstance(edits, list):
                edits_by_uri.setdefault(uri, []).extend(edits)
        return edits_by_uri
    changes = workspace_edit.get("changes")
    if isinstance(changes, dict):
        for uri, edits in changes.items():
            if isinstance(edits, list):
                edits_by_uri.setdefault(uri, []).extend(edits)
    return edits_by_uri


def format_document_symbols(symbols: list, depth: int = 0) -> list[dict]:
    """Flatten LSP document symbols into a list with hierarchy depth.

    Accepts both hierarchical DocumentSymbol and flat SymbolInformation shapes.
    """
    results: list[dict] = []
    for sym in symbols:
        if not isinstance(sym, dict):
            continue
        if "location" in sym:
            range_info = sym.get("location", {}).get("range", {})
            selection_range = range_info
        else:
            range_info = sym.get("range", {})
            selection_range = sym.get("selectionRange", range_info)
        results.append(
            {
                "name": sym.get("name", ""),
                "kind": SymbolKind.name_for_kind(sym.get("kind", 0)),
                "line": selection_range.get("start", {}).get("line", 0) + 1,
                "end_line": range_info.get("end", {}).get("line", 0) + 1,
                "character": selection_range.get("start", {}).get("character", 0),
                "detail": sym.get("detail", ""),
                "depth": depth,
            }
        )
        children = sym.get("children", [])
        if children:
            results.extend(format_document_symbols(children, depth + 1))
    return results
