"""What to tell a model whose file tool named a path that does not exist.

A model names paths from memory: a note written before a restructure, a layout
it guessed, a relative path it meant against the project root while the process
stands in another directory. Telling it only "not found" costs a round of
guessing, so the hint says where the path probably is.

Two answers, the cheaper first. A relative path that exists under the project
root is reported, never read: the model decides whether that was the file it
meant. Otherwise the project tree is searched for names like the missing one.
The search is bounded in entries and in time, and never enters the directories
no one means to find a file in.
"""

import os
import re
import time
from collections import deque

from zrb.llm.contracts.shared.ambient_state import get_active_worktree
from zrb.llm.contracts.util.git import checkout_root
from zrb.util.match import fuzzy_match

MAX_SUGGESTIONS = 3
MAX_VISITED_ENTRIES = 20000
SEARCH_BUDGET_SECONDS = 0.3
# Path-looking tokens a claim is checked for, at most this many per claim.
MAX_CLAIM_PATH_CHECKS = 4
# A run of path characters with a separator in it, not part of a URL or a word.
_PATH_TOKEN = re.compile(r"(?<![\w:/.~-])(?:~|\.{1,2})?/?[\w.\-]+(?:/[\w.\-]+)+/?")
# A fuzzy match on a shorter name than this is noise.
_MIN_FUZZY_NAME_LENGTH = 3

_SKIPPED_DIRS = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".tox",
        "site-packages",
    }
)


def describe_missing_path(path: str, abs_path: str) -> str:
    """A short hint for the missing *path* (resolved to *abs_path*), or `""`.

    The hint names an absolute path the model can pass to its next call.
    """
    root = project_root()
    relocated = _find_under_root(path, root)
    if relocated and relocated != abs_path:
        return (
            f"It exists relative to the project root: {relocated} "
            "(not used; retry with that path if it is the one you meant)."
        )
    similar = find_similar_paths(abs_path, root)
    if similar:
        return "Similar existing paths: " + ", ".join(similar) + "."
    return ""


def describe_missing_claim_paths(text: str) -> str:
    """` (not found here: a/b, c/d)` for the paths *text* names that do not exist.

    A remembered claim can name a path from before a restructure, or from
    another checkout; the marker tells the reader to verify it rather than
    trust it. `""` when every path checked exists or none looks like a path.
    Only the first `MAX_CLAIM_PATH_CHECKS` path-looking tokens are checked,
    each with one `stat` call."""
    root = project_root()
    missing: list[str] = []
    for token in _path_tokens(text)[:MAX_CLAIM_PATH_CHECKS]:
        if not _is_existing_here(token, root) and token not in missing:
            missing.append(token)
    return f" (not found here: {', '.join(missing)})" if missing else ""


def project_root() -> str:
    """The checkout root of the active worktree or current directory.

    Falls back to that directory itself outside a git checkout."""
    base = get_active_worktree() or os.getcwd()
    return checkout_root(base) or base


def find_similar_paths(
    missing: str, root: str, limit: int = MAX_SUGGESTIONS
) -> list[str]:
    """Up to *limit* existing paths under *root* named like *missing*'s basename.

    Exact basename first, then fuzzy matches; between equals, the one sharing
    more of the missing path's directory names ranks first. The walk is
    breadth-first and capped, so a huge tree costs a bounded wait."""
    name = os.path.basename(missing.rstrip(os.sep))
    if not name or not os.path.isdir(root):
        return []
    wanted_dirs = set(os.path.dirname(missing).split(os.sep)) - {""}
    ranked: list[tuple[tuple[int, int, float], str]] = []
    for found_dir, entry in _walk_entries(root):
        match = _rank_name(entry, name)
        if match is None:
            continue
        shared = len(wanted_dirs & set(found_dir.split(os.sep)))
        tier, score = match
        ranked.append(((tier, -shared, score), os.path.join(found_dir, entry)))
    ranked.sort(key=lambda item: item[0])
    return [path for _, path in ranked[:limit]]


def _path_tokens(text: str) -> list[str]:
    """The tokens of *text* that read as file paths, not as `and/or` or a date."""
    tokens = []
    for token in (m.group(0).rstrip(".") for m in _PATH_TOKEN.finditer(text)):
        segments = [p for p in token.split("/") if p]
        if len(segments) < 2 and not token.startswith(("/", "~")):
            continue
        if all(p.isdigit() for p in segments):
            continue
        has_extension = "." in segments[-1].strip(".")
        if has_extension or token.startswith(("/", "~", ".")) or len(segments) >= 3:
            tokens.append(token)
    return tokens


def _is_existing_here(token: str, root: str) -> bool:
    expanded = os.path.expanduser(token)
    if os.path.isabs(expanded):
        return os.path.exists(expanded)
    return os.path.exists(os.path.join(root, expanded)) or os.path.exists(expanded)


def _find_under_root(path: str, root: str) -> str:
    """The existing path a relative *path* names under *root*, or `""`.

    Leading components are dropped one by one, while two remain, because a
    model often prefixes the project's own directory name (`zrb/src/zrb`)."""
    expanded = os.path.expanduser(path)
    if os.path.isabs(expanded):
        return ""
    parts = [p for p in os.path.normpath(expanded).split(os.sep) if p not in ("", ".")]
    if not parts or parts[0] == "..":
        return ""
    last_start = max(0, len(parts) - 2)
    for start in range(last_start + 1):
        candidate = os.path.join(root, *parts[start:])
        if os.path.exists(candidate):
            return candidate
    return ""


def _rank_name(entry: str, name: str) -> tuple[int, float] | None:
    """`(tier, score)` of *entry* as a match for *name*, lower being better."""
    lowered = entry.lower()
    if lowered == name.lower():
        return 0, 0.0
    stem = os.path.splitext(name)[0]
    if len(stem) < _MIN_FUZZY_NAME_LENGTH:
        return None
    matched, score = fuzzy_match(lowered, stem)
    return (1, score) if matched else None


def _walk_entries(root: str):
    """`(directory, entry name)` for the tree under *root*, breadth-first.

    Stops at `MAX_VISITED_ENTRIES` entries or `SEARCH_BUDGET_SECONDS`;
    symlinks are not followed."""
    deadline = time.monotonic() + SEARCH_BUDGET_SECONDS
    visited = 0
    queue = deque([root])
    while queue:
        current = queue.popleft()
        try:
            with os.scandir(current) as it:
                entries = sorted(it, key=lambda e: e.name)
        except OSError:
            continue
        for entry in entries:
            visited += 1
            if visited > MAX_VISITED_ENTRIES or time.monotonic() > deadline:
                return
            is_dir = entry.is_dir(follow_symlinks=False)
            if is_dir and entry.name in _SKIPPED_DIRS:
                continue
            yield current, entry.name
            if is_dir:
                queue.append(entry.path)
