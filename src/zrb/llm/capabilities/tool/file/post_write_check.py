"""Post-write/post-edit diagnostics for ``Write`` and ``Edit`` results.

Merges LSP errors with a static check (Python: ``ast`` + ``pyflakes``),
deduplicated by ``(line, message)``. The static check always runs because
servers differ in severity (pylsp may report undefined names as warnings).

The two kinds of LSP error are read differently. A **parse or syntax error** is
about the file itself, so it counts wherever the file sits, and for a language
with no static fallback here (JavaScript, TypeScript, C++) it is the only signal
that exists. A **resolution error** is about the file's surroundings: outside a
project there is no import graph to resolve against, so ``Import "x" could not
be resolved`` describes ``/tmp`` rather than what was written, and would frame a
correct write as a failed edit. Outside a project those are dropped. Inside one,
in Python, they count only on a line the write added: a server started without
the project's interpreter cannot resolve any of its imports, and an edit that
left those lines alone did not break them. Other languages keep them all, since
a C `#include HEADER` can break when only the `#define` above it changed.
Everything else is kept, including a message this module does not recognise,
because noise is recoverable and a hidden syntax error is not.
"""

from __future__ import annotations

import ast
import difflib
import os
from typing import NamedTuple

from zrb.llm.capabilities.lsp.manager.manager import lsp_manager

_MAX_ERRORS_SHOWN = 5

# Codes a server emits only when it cannot resolve something in its project.
_PROJECT_DEPENDENT_CODES = frozenset(
    {
        # pyright / pylsp
        "reportMissingImports",
        "reportMissingModuleSource",
        # tsserver: cannot find module / cannot find type definition file
        "2307",
        "2792",
        # clangd: include not found
        "pp_file_not_found",
        "pp_hash_symbol_not_found",
    }
)

# The same fact in the wording servers use when no stable code is attached.
# An unrecognised message is deliberately *not* treated as project-dependent.
_PROJECT_DEPENDENT_PHRASES = (
    "could not be resolved",
    "cannot find module",
    "cannot find type definition file",
    "cannot find lib definition",
    "cannot find name 'require'",
    "cannot find name 'module'",
    "unable to resolve",
    "file not found",
    "no such file or directory",
    "not found in include path",
)


# Where an import line resolves on its own text and the environment alone, so a
# line the write kept cannot have been broken by it. Not C or C++: `#include
# HEADER` resolves through a `#define` the write may have changed above it.
_SELF_CONTAINED_IMPORT_SUFFIXES = (".py", ".pyi", ".pyw")


async def format_post_write_diagnostics(
    abs_path: str, previous_content: str | None = None
) -> str:
    """A ``[DIAGNOSTIC]`` block when the edit introduced errors, else ``""``.

    *previous_content* is the file before the write, or None for a new file;
    a resolution error on a line it already held is not the write's doing.
    The ``[SYSTEM SUGGESTION]`` makes the model re-read before editing again
    rather than editing blind.
    """
    if not os.path.isfile(abs_path):
        return ""
    errors = _dedupe_errors(await _collect_errors(abs_path, previous_content))
    if not errors:
        return ""
    return _format_failure(abs_path, errors)


def compose_write_result(outcome: str, diagnostics: str) -> str:
    """Join a write tool's *outcome* line to its post-write *diagnostics*.

    Diagnostics lead: a result opening with "Successfully updated" reads as
    success to the model however the body contradicts it.
    """
    if not diagnostics:
        return outcome
    return f"{diagnostics}\n\nWhat landed: {outcome}"


async def _collect_errors(
    abs_path: str, previous_content: str | None
) -> list[tuple[int, str]]:
    """LSP errors that are the write's doing, then the static check's errors."""
    untouched_lines = _get_untouched_lines(abs_path, previous_content)
    is_in_project = lsp_manager.has_project_context(abs_path)
    lsp_errors = [
        (error.line, error.message)
        for error in await _query_lsp_errors(abs_path)
        if not _is_project_dependent(error)
        or (is_in_project and error.line not in untouched_lines)
    ]
    return lsp_errors + _get_static_check_errors(abs_path)


def _dedupe_errors(errors: list[tuple[int, str]]) -> list[tuple[int, str]]:
    seen: set[tuple[int, str]] = set()
    unique: list[tuple[int, str]] = []
    for line, message in errors:
        key = (line, message.strip())
        if key in seen:
            continue
        seen.add(key)
        unique.append((line, message))
    return unique


def _format_failure(abs_path: str, errors: list[tuple[int, str]]) -> str:
    preview = "\n".join(
        f"  L{line}: {msg.strip()}" for line, msg in errors[:_MAX_ERRORS_SHOWN]
    )
    overflow = (
        f"\n  ... and {len(errors) - _MAX_ERRORS_SHOWN} more"
        if len(errors) > _MAX_ERRORS_SHOWN
        else ""
    )
    return (
        f"FAILED: the bytes reached disk, but {abs_path} is now broken — "
        "treat this as a failed edit, not a completed one.\n"
        f"[DIAGNOSTIC]: {len(errors)} error(s):\n"
        f"{preview}{overflow}\n"
        "[SYSTEM SUGGESTION]: Do not issue another edit to this file from memory. "
        "`Read` the file (or the lines above) to see its current state first, then "
        "make one targeted fix. If the errors "
        "name something outside this file (a missing import, an undefined symbol "
        "defined elsewhere), fix that file rather than re-editing this one."
    )


class _LspDiagnostic(NamedTuple):
    line: int
    message: str
    code: str


async def _query_lsp_errors(abs_path: str) -> list[_LspDiagnostic]:
    """LSP-reported errors for the file, or ``[]`` when LSP has none or fails."""
    try:
        result = await lsp_manager.get_diagnostics(abs_path, severity="error")
    except Exception:
        return []
    if not isinstance(result, dict) or not result.get("found"):
        return []
    diagnostics = result.get("diagnostics") or []
    if not isinstance(diagnostics, list):
        return []
    return [
        _LspDiagnostic(d.get("line", 1), d.get("message", ""), str(d.get("code") or ""))
        for d in diagnostics
    ]


def _get_untouched_lines(abs_path: str, previous_content: str | None) -> set[int]:
    """1-based numbers of the lines of *abs_path* a diff against *previous_content* keeps.

    A diff rather than text membership: a second copy of an existing line is
    one the write added. Lines are compared stripped, so a re-indented line
    still counts as kept, and an edit above an import moves it without
    touching it.
    """
    if not previous_content or not abs_path.endswith(_SELF_CONTAINED_IMPORT_SUFFIXES):
        return set()
    try:
        with open(abs_path, "r", encoding="utf-8") as f:
            current_lines = [line.strip() for line in f.read().splitlines()]
    except (OSError, UnicodeDecodeError):
        return set()
    previous_lines = [line.strip() for line in previous_content.splitlines()]
    matcher = difflib.SequenceMatcher(
        None, previous_lines, current_lines, autojunk=False
    )
    return {
        current_index + 1
        for block in matcher.get_matching_blocks()
        for current_index in range(block.b, block.b + block.size)
    }


def _is_project_dependent(diagnostic: _LspDiagnostic) -> bool:
    """Whether this error is about the file's surroundings rather than its content.

    Only these are dropped outside a project, and only because the alternative —
    asking nothing at all — hides the parse errors a language server is the sole
    source of. The check errs toward keeping: an unknown message stays.
    """
    if diagnostic.code in _PROJECT_DEPENDENT_CODES:
        return True
    message = diagnostic.message.lower()
    return any(phrase in message for phrase in _PROJECT_DEPENDENT_PHRASES)


def _get_static_check_errors(abs_path: str) -> list[tuple[int, str]]:
    if abs_path.endswith(".py"):
        return _get_python_static_errors(abs_path)
    return []


def _get_python_static_errors(abs_path: str) -> list[tuple[int, str]]:
    """Syntax errors and undefined names only; unused-name warnings are mid-edit noise."""
    try:
        with open(abs_path, "r", encoding="utf-8") as f:
            content = f.read()
    except Exception:
        return []

    try:
        tree = ast.parse(content, filename=abs_path)
    except SyntaxError as e:
        line = e.lineno or 1
        return [(line, f"SyntaxError: {e.msg}")]

    try:
        # lazy: heavy third-party — pyflakes is optional
        from pyflakes import checker as _pyflakes_checker
        from pyflakes.messages import UndefinedExport, UndefinedLocal, UndefinedName
    except Exception:
        return []

    blocking = (UndefinedName, UndefinedExport, UndefinedLocal)
    chk = _pyflakes_checker.Checker(tree, filename=abs_path)
    out: list[tuple[int, str]] = []
    for msg in chk.messages:
        if not isinstance(msg, blocking):
            continue
        try:
            human = msg.message % msg.message_args
        except Exception:
            human = str(msg)
        out.append((msg.lineno, human))
    return out
