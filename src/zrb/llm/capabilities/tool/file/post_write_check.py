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

Only what the write broke is a **failure**. The ``ast``/pyflakes check reports
a name that was already undefined before the write as nothing, and a syntax
error always. A language server's *opinion* is a **note**, never a failure: a
resolution error that survives the rules above (a server that resolves ``zrb``
to another checkout reads a symbol added in a git worktree as unknown), and a
type-checker rule violation (pyright's ``report*`` codes), which only counts on
a line the write added because a type error elsewhere in the file was there
before. A note says "verify if relevant"; it never says "failed edit".
"""

from __future__ import annotations

import ast
import difflib
import os
from collections import Counter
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
    "is unknown import symbol",
    "is not a known attribute of module",
    "file not found",
    "no such file or directory",
    "not found in include path",
)


# A type checker names the rule it broke; a parse error carries no such code.
_TYPE_CHECKER_CODE_PREFIX = "report"

# Rules the static check already answers for a Python file, with less noise.
_COVERED_BY_STATIC_CHECK_CODES = frozenset({"reportUndefinedVariable"})

# Where an import line resolves on its own text and the environment alone, so a
# line the write kept cannot have been broken by it. Not C or C++: `#include
# HEADER` resolves through a `#define` the write may have changed above it.
_SELF_CONTAINED_IMPORT_SUFFIXES = (".py", ".pyi", ".pyw")


async def format_post_write_diagnostics(
    abs_path: str, previous_content: str | None = None
) -> str:
    """A ``FAILED`` block when the edit broke the file, a ``[NOTE]`` for a
    server's opinion alone, else ``""``.

    *previous_content* is the file before the write, or None for a new file;
    a diagnostic on a line it already held, or a name it already left
    undefined, is not the write's doing. The ``[SYSTEM SUGGESTION]`` of a
    failure makes the model re-read before editing again rather than editing
    blind.
    """
    if not os.path.isfile(abs_path):
        return ""
    failures, notes = await _collect_findings(abs_path, previous_content)
    failures, notes = _dedupe_errors(failures), _dedupe_errors(notes)
    if failures:
        return _format_failure(abs_path, failures, notes)
    return _format_notes(notes)


def compose_write_result(outcome: str, diagnostics: str) -> str:
    """Join a write tool's *outcome* line to its post-write *diagnostics*.

    A failure leads: a result opening with "Successfully updated" reads as
    success to the model however the body contradicts it. A note follows the
    outcome, because the write did succeed.
    """
    if not diagnostics:
        return outcome
    if not diagnostics.startswith(_FAILURE_PREFIX):
        return f"{outcome}\n{diagnostics}"
    return f"{diagnostics}\n\nWhat landed: {outcome}"


async def _collect_findings(
    abs_path: str, previous_content: str | None
) -> tuple[list[tuple[int, str]], list[tuple[int, str]]]:
    """``(failures, notes)``: what the write broke, and what a server merely says.

    A failure is a parse error, a language server's unrecognised error, or the
    static check's finding. A note is a resolution error or a type-checker
    complaint, each only on a line the write added.
    """
    untouched_lines = _get_untouched_lines(abs_path, previous_content)
    is_in_project = lsp_manager.has_project_context(abs_path)
    has_static_check = abs_path.endswith(".py")
    failures: list[tuple[int, str]] = []
    notes: list[tuple[int, str]] = []
    for error in await _query_lsp_errors(abs_path):
        finding = (error.line, error.message)
        if _is_project_dependent(error):
            if is_in_project and error.line not in untouched_lines:
                notes.append(finding)
        elif _is_type_checker_error(error):
            is_covered = has_static_check and error.code in (
                _COVERED_BY_STATIC_CHECK_CODES
            )
            if error.line not in untouched_lines and not is_covered:
                notes.append(finding)
        else:
            failures.append(finding)
    failures.extend(_get_static_check_errors(abs_path, previous_content))
    return failures, notes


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


_FAILURE_PREFIX = "FAILED:"


def _preview_errors(errors: list[tuple[int, str]]) -> str:
    preview = "\n".join(
        f"  L{line}: {msg.strip()}" for line, msg in errors[:_MAX_ERRORS_SHOWN]
    )
    if len(errors) > _MAX_ERRORS_SHOWN:
        preview += f"\n  ... and {len(errors) - _MAX_ERRORS_SHOWN} more"
    return preview


def _format_notes(notes: list[tuple[int, str]]) -> str:
    """The non-failing block, or ``""`` when the server had nothing to add."""
    if not notes:
        return ""
    return (
        f"[NOTE]: the language server reports {len(notes)} issue(s) on lines you "
        "wrote; verify if relevant (import and type findings are often "
        "environment noise, not a failed edit):\n"
        f"{_preview_errors(notes)}"
    )


def _format_failure(
    abs_path: str,
    errors: list[tuple[int, str]],
    notes: list[tuple[int, str]],
) -> str:
    failure = (
        f"{_FAILURE_PREFIX} the bytes reached disk, but {abs_path} is now broken — "
        "treat this as a failed edit, not a completed one.\n"
        f"[DIAGNOSTIC]: {len(errors)} error(s):\n"
        f"{_preview_errors(errors)}\n"
        "[SYSTEM SUGGESTION]: Do not issue another edit to this file from memory. "
        "`Read` the file (or the lines above) to see its current state first, then "
        "make one targeted fix. If the errors "
        "name something outside this file (a missing import, an undefined symbol "
        "defined elsewhere), fix that file rather than re-editing this one."
    )
    return f"{failure}\n{_format_notes(notes)}" if notes else failure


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


def _is_type_checker_error(diagnostic: _LspDiagnostic) -> bool:
    """Whether a type checker flagged a rule (pyright's ``reportCallIssue`` ...).

    A parse error carries no rule code, so it never matches and stays a failure.
    """
    return diagnostic.code.startswith(_TYPE_CHECKER_CODE_PREFIX)


def _get_static_check_errors(
    abs_path: str, previous_content: str | None
) -> list[tuple[int, str]]:
    if abs_path.endswith(".py"):
        return _get_python_static_errors(abs_path, previous_content)
    return []


def _get_python_static_errors(
    abs_path: str, previous_content: str | None
) -> list[tuple[int, str]]:
    """Syntax errors, and undefined names the write added; unused names are mid-edit noise."""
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

    undefined = _find_undefined_names(tree, abs_path)
    if not undefined or not previous_content:
        return undefined
    try:
        previous_tree = ast.parse(previous_content, filename=abs_path)
    except SyntaxError:
        return undefined
    return _drop_preexisting(undefined, _find_undefined_names(previous_tree, abs_path))


def _find_undefined_names(tree: ast.AST, abs_path: str) -> list[tuple[int, str]]:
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


def _drop_preexisting(
    current: list[tuple[int, str]], previous: list[tuple[int, str]]
) -> list[tuple[int, str]]:
    """*current* without the findings *previous* already had, matched by message.

    By message and count, not line: an edit above shifts every line below it,
    and a second use of a name left undefined is one the write added.
    """
    remaining = Counter(message for _, message in previous)
    added: list[tuple[int, str]] = []
    for line, message in current:
        if remaining[message] > 0:
            remaining[message] -= 1
        else:
            added.append((line, message))
    return added
