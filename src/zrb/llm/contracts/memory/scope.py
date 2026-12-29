"""Hierarchical project scope normalization, prefix inheritance and resolution.

A scope is either ``*`` (global) or a slash-separated hierarchy of lowercase
kebab/alphanumeric segments such as ``bsim``, ``bsim/umg`` or
``bsim/umg/a-special-umg``.

Working inside ``bsim/umg/a-special-umg`` inherits every ancestor:
``("*", "bsim", "bsim/umg", "bsim/umg/a-special-umg")``. Unrelated scopes
never pollute the active session's projection or automatic recall.
"""

from __future__ import annotations

import os
import re
import subprocess

from zrb.config.config import CFG

GLOBAL_SCOPE = "*"
MAX_SCOPE_CHARS = 128
SCOPE_MARKER_FILE = ".zrb-scope"

_SEGMENT_RE = re.compile(r"^[a-z0-9]+(?:[-_][a-z0-9]+)*$")


def normalize_scope(raw: str | None) -> str:
    """Normalize *raw* into a canonical scope string (``*`` when empty)."""
    text = (raw or "").strip().lower()
    if not text or text in (GLOBAL_SCOPE, "global", "project:*"):
        return GLOBAL_SCOPE
    if text.startswith("project:"):
        text = text[len("project:") :].strip()
    parts = [
        part.strip() for part in text.replace("\\", "/").split("/") if part.strip()
    ]
    return "/".join(parts) if parts else GLOBAL_SCOPE


def scope_error(scope: str) -> str | None:
    """Return why *scope* is invalid, or ``None`` when valid."""
    text = scope.strip()
    if text == GLOBAL_SCOPE:
        return None
    if not text:
        return "scope cannot be empty; use '*' for global or 'org/project'."
    if len(text) > MAX_SCOPE_CHARS:
        return f"scope is at most {MAX_SCOPE_CHARS} characters ({len(text)} given)."
    if "\\" in text or ".." in text.split("/"):
        return f"scope {text!r} cannot contain backslashes or '..'."
    for segment in text.split("/"):
        if not _SEGMENT_RE.match(segment):
            return (
                f"scope segment {segment!r} must be lowercase letters, digits, "
                "hyphens or underscores (e.g. 'bsim/umg/a-special-umg')."
            )
    return None


def scope_ancestors(scope: str) -> tuple[str, ...]:
    """Every scope inherited by *scope*, broadest first."""
    norm = normalize_scope(scope)
    if norm == GLOBAL_SCOPE:
        return (GLOBAL_SCOPE,)
    parts = norm.split("/")
    chain = [GLOBAL_SCOPE]
    for index in range(1, len(parts) + 1):
        chain.append("/".join(parts[:index]))
    return tuple(chain)


def is_scope_inherited(entry_scope: str, active_scope: str) -> bool:
    """Whether *entry_scope* applies to a session running in *active_scope*."""
    return normalize_scope(entry_scope) in scope_ancestors(active_scope)


def common_scope(first: str, second: str) -> str:
    """Longest common ancestor scope shared by *first* and *second*."""
    a = normalize_scope(first)
    b = normalize_scope(second)
    if a == b:
        return a
    if a == GLOBAL_SCOPE or b == GLOBAL_SCOPE:
        return GLOBAL_SCOPE
    shared: list[str] = []
    for seg_a, seg_b in zip(a.split("/"), b.split("/")):
        if seg_a != seg_b:
            break
        shared.append(seg_a)
    return "/".join(shared) if shared else GLOBAL_SCOPE


_LOG_SCOPE_TAG_RE = re.compile(r"\(([^()]*)\)\s*$")


def extract_log_line_scope(line: str) -> str:
    """Return the normalized scope tag inside a log line's trailing ``(...)``, or ``*``."""
    match = _LOG_SCOPE_TAG_RE.search(line)
    if not match:
        return GLOBAL_SCOPE
    for raw_tag in match.group(1).split(","):
        token = raw_tag.strip()
        if token.lower().startswith("scope:"):
            candidate = normalize_scope(token[6:])
            if scope_error(candidate) is None:
                return candidate
    return GLOBAL_SCOPE


def scope_affinity(entry_scope: str, active_scope: str) -> float:
    """Ranking multiplier for *entry_scope* while running in *active_scope*."""
    entry = normalize_scope(entry_scope)
    active = normalize_scope(active_scope)
    if entry == active:
        return 1.5 if active != GLOBAL_SCOPE else 1.0
    if entry == GLOBAL_SCOPE:
        return 1.0
    if entry in scope_ancestors(active):
        return 1.25
    return 0.4


def extract_git_remote_scope(remote_url: str) -> str | None:
    """Turn a git remote URL into ``org/repo`` (e.g. ``bsim/umg``), or ``None``."""
    text = remote_url.strip()
    if not text:
        return None
    if ":" in text and "://" not in text:
        path = text.split(":", 1)[1]
    elif "://" in text:
        parts = text.split("://", 1)[1].split("/", 1)
        path = parts[1] if len(parts) == 2 else ""
    else:
        return None
    if path.endswith(".git"):
        path = path[:-4]
    candidate = normalize_scope(path)
    if candidate == GLOBAL_SCOPE or scope_error(candidate) is not None:
        return None
    return candidate


def resolve_active_scope(
    cwd: str | None = None,
    *,
    explicit_scope: str | None = None,
    workspace_roots: tuple[str, ...] | None = None,
) -> str:
    """Resolve the active project scope deterministically from config and *cwd*.

    Precedence: explicit override (or ``CFG.LLM_MEMORY_SCOPE``) ->
    ``.zrb-scope`` walking upward -> configured workspace root relative path ->
    git ``origin`` remote path -> repository/directory basename -> ``*``.
    """
    chosen = explicit_scope if explicit_scope is not None else CFG.LLM_MEMORY_SCOPE
    if chosen and chosen.strip():
        norm = normalize_scope(chosen)
        if scope_error(norm) is None:
            return norm
    directory = os.path.abspath(cwd or os.getcwd())
    roots = (
        workspace_roots
        if workspace_roots is not None
        else _configured_workspace_roots()
    )
    for resolver in (
        lambda: _scope_from_marker(directory),
        lambda: _scope_from_workspace_roots(directory, roots),
        lambda: _scope_from_git_remote(directory),
    ):
        found = resolver()
        if found:
            return found
    base = normalize_scope(os.path.basename(directory))
    return base if scope_error(base) is None else GLOBAL_SCOPE


def _configured_workspace_roots() -> tuple[str, ...]:
    raw = CFG.LLM_MEMORY_WORKSPACE_ROOTS or ""
    if not raw.strip():
        return ()
    parts = [
        item.strip()
        for item in re.split(rf"[,{re.escape(os.pathsep)}]", raw)
        if item.strip()
    ]
    return tuple(os.path.abspath(os.path.expanduser(item)) for item in parts)


def _scope_from_marker(directory: str) -> str | None:
    current = directory
    while True:
        marker = os.path.join(current, SCOPE_MARKER_FILE)
        if os.path.isfile(marker):
            first = _read_first_line(marker)
            if first is not None:
                norm = normalize_scope(first)
                if scope_error(norm) is None:
                    return norm
        parent = os.path.dirname(current)
        if parent == current:
            return None
        current = parent


def _read_first_line(path: str) -> str | None:
    try:
        with open(path, encoding="utf-8") as f:
            return f.readline().strip()
    except (OSError, UnicodeError):
        return None


def _scope_from_workspace_roots(directory: str, roots: tuple[str, ...]) -> str | None:
    for root in roots:
        try:
            if os.path.commonpath([directory, root]) == root and directory != root:
                rel = os.path.relpath(directory, root)
                norm = normalize_scope(rel)
                if scope_error(norm) is None:
                    return norm
        except ValueError:
            continue
    return None


def _scope_from_git_remote(directory: str) -> str | None:
    try:
        done = subprocess.run(
            ["git", "config", "--get", "remote.origin.url"],
            cwd=directory,
            capture_output=True,
            text=True,
            timeout=3,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if done.returncode != 0:
        return None
    return extract_git_remote_scope(done.stdout)
