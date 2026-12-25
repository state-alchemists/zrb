"""`LS` and `Glob`: a directory tree's shape, and the paths matching a pattern.

Both record what they showed, which is what lets a later `Rm` or `Mv` act on those
paths. A pattern that would resolve outside the named directory is refused, because
the sandbox gate judges only that directory. Searching inside files is `Grep`'s job;
the walk that matches a pattern is `glob_walk`'s.
"""

import os
from typing import Annotated

from pydantic import Field

from zrb.config.config import CFG
from zrb.llm.capabilities.permission import Capability, tag
from zrb.llm.capabilities.sandbox import is_read_allowed_now
from zrb.llm.capabilities.tool.file.glob_walk import (  # noqa: F401
    MAX_GLOB_ENTRIES,
    walk_glob_matches,
)
from zrb.llm.capabilities.tool.file.observation import record_listed
from zrb.llm.capabilities.tool.purpose import Purpose, requires_purpose
from zrb.llm.contracts.shared.ambient_state import resolve_worktree_path
from zrb.llm.contracts.shared.path_miss import describe_missing_path
from zrb.llm.contracts.util.git_visible import without_gitignored
from zrb.util.file import walk_files
from zrb.util.truncate import truncate_items

DEFAULT_EXCLUDED_PATTERNS = [
    "__pycache__",
    "*.pyc",
    "*.pyo",
    "*.pyd",
    ".Python",
    "build",
    "dist",
    ".env",
    ".venv",
    "env",
    "venv",
    ".idea",
    ".vscode",
    ".git",
    "node_modules",
    ".pytest_cache",
    ".coverage",
    "htmlcov",
    ".claude",
]


@requires_purpose
def list_files(
    path: Annotated[str, Field(description="Directory to list.")] = ".",
    exclude_patterns: Annotated[
        list[str] | None,
        Field(
            description="Globs to skip; default .git, node_modules, etc. [] skips none."
        ),
    ] = None,
    include_hidden: Annotated[bool, Field(description="Include dotfiles.")] = False,
    depth: Annotated[
        int, Field(description="Directory levels to descend; 1 is direct children.")
    ] = 3,
    gitignore: Annotated[
        bool, Field(description="False also lists .gitignore'd files.")
    ] = True,
    summary: Annotated[
        bool, Field(description="True returns file counts per top-level directory.")
    ] = False,
    purpose: Purpose = "",
) -> dict[str, object]:
    """
    Lists a directory tree, for orienting in an unfamiliar area of a project.

    When you already know the name or extension you want, Glob is narrower;
    when you want what is *inside* the files, Grep. Listing a large tree to
    locate one file you could have named is the expensive way to find it.

    A git checkout hides what `.gitignore` excludes (generated coverage HTML,
    build output), so the listing is the repository's real shape.

    Listing several places? Put every call in one response, not one call per
    round — unless System Context says this model cannot batch.
    """
    abs_path = resolve_worktree_path(path)
    if not os.path.exists(abs_path):
        return _path_missing_error(path, abs_path)

    sorted_files = walk_files(
        abs_path,
        include_hidden=include_hidden,
        depth=depth,
        excluded_patterns=_resolve_excludes(exclude_patterns),
    )
    if gitignore:
        sorted_files = without_gitignored(abs_path, sorted_files)
    if summary:
        return {
            "path": abs_path,
            "total_files": len(sorted_files),
            "directories": _summarize_by_top_level(sorted_files),
        }
    return _listing_result(abs_path, sorted_files)


@requires_purpose
def glob_files(
    pattern: Annotated[str, Field(description="e.g. **/*.py")],
    path: Annotated[str, Field(description="Directory to search.")] = ".",
    exclude_patterns: Annotated[
        list[str] | None,
        Field(
            description="Globs to skip; default .git, node_modules, etc. [] skips none."
        ),
    ] = None,
    include_hidden: Annotated[bool, Field(description="Match dotfiles.")] = False,
    gitignore: Annotated[
        bool, Field(description="False also returns .gitignore'd files.")
    ] = True,
    purpose: Purpose = "",
) -> dict[str, object]:
    """
    Finds files by name or extension, anywhere under a directory.

    This searches paths, not contents — use Grep to search what is inside the
    files, and LS when you do not yet know what you are looking for.

    The pattern is relative to `path`: an absolute one, or one that climbs out
    with `..`, names files the sandbox never judged and is refused. A match that
    resolves into a sandbox deny-read root anyway — a symlinked segment inside
    the searched directory — is left out and counted in `warning`.

    A git checkout hides what `.gitignore` excludes, matching LS.

    Looking for several patterns? Put every call in one response, not one call
    per round — unless System Context says this model cannot batch.
    """
    abs_path = resolve_worktree_path(path)
    if not os.path.exists(abs_path):
        return _path_missing_error(path, abs_path)

    escape = _pattern_escape_reason(abs_path, pattern)
    if escape is not None:
        return {
            "error": (
                f"Pattern must search inside the directory it is given: {escape}. "
                "[SYSTEM SUGGESTION]: pass a relative pattern such as '**/*.py' "
                "and name the directory to search with `path`."
            )
        }

    rel_pattern = os.path.relpath(
        os.path.normpath(os.path.join(abs_path, pattern)), abs_path
    )
    found_files, denied_count, walk_warning = walk_glob_matches(
        abs_path=abs_path,
        rel_pattern=rel_pattern,
        patterns_to_exclude=_resolve_excludes(exclude_patterns),
        include_hidden=include_hidden,
    )
    sorted_files = sorted(found_files)
    if gitignore:
        sorted_files = without_gitignored(abs_path, sorted_files)

    result = _listing_result(abs_path, sorted_files)
    warning = _join_glob_warnings(walk_warning, denied_count)
    if warning:
        result["warning"] = warning
    return result


def _resolve_excludes(exclude_patterns: list[str] | None) -> list[str]:
    if exclude_patterns is not None:
        return exclude_patterns
    return DEFAULT_EXCLUDED_PATTERNS


def _path_missing_error(path: str, abs_path: str) -> dict[str, object]:
    hint = describe_missing_path(path, abs_path, is_read_allowed_now)
    hint = f"{hint} " if hint else ""
    return {
        "error": (
            f"Path does not exist: {abs_path}. "
            f"[SYSTEM SUGGESTION]: {hint}List the nearest parent that does "
            "exist to see the real layout."
        )
    }


def _join_glob_warnings(walk_warning: str | None, denied_count: int) -> str:
    warnings: list[str] = []
    if walk_warning:
        warnings.append(walk_warning)
    if denied_count > 0:
        warnings.append(
            f"{denied_count} file(s) were excluded by the sandbox deny-read "
            "policy; they are not listed."
        )
    return " ".join(warnings)


def _summarize_by_top_level(files: list[str]) -> list[dict[str, str | int]]:
    """File counts per immediate child (`.` for files directly in the root)."""
    counts: dict[str, int] = {}
    for path in files:
        top = path.split(os.sep, 1)[0] if os.sep in path else "."
        counts[top] = counts.get(top, 0) + 1
    return [{"path": top, "files": count} for top, count in sorted(counts.items())]


def _listing_result(abs_path: str, sorted_files: list[str]) -> dict[str, object]:
    """Cap the listing and record what was shown for RM's listed-path check."""
    truncated, omitted = _truncate_file_list(sorted_files)
    record_listed(abs_path, [os.path.join(abs_path, p) for p in truncated])
    if omitted is None:
        return {"files": sorted_files}
    return {
        "files": truncated,
        "truncation_notice": (
            f"[TRUNCATED {omitted} files. Showing first {len(truncated)} "
            f"of {len(sorted_files)}.]"
        ),
    }


def _truncate_file_list(
    sorted_files: list[str],
) -> tuple[list[str], int | None]:
    """Head-keep within the output budget; ``(files, omitted_count or None)``."""
    kept, omitted = truncate_items(sorted_files, CFG.LLM_MAX_OUTPUT_CHARS)
    return kept, (omitted or None)


def _pattern_escape_reason(abs_path: str, pattern: str) -> str | None:
    """Why *pattern* would search outside *abs_path*, or ``None``.

    ``os.path.join`` throws *abs_path* away for an absolute pattern, and a ``..``
    segment climbs out of it. The sandbox gate judges the ``path`` argument, so a
    search rooted anywhere else lists files the sandbox never saw; the join has to
    land inside the directory the caller named.
    """
    if os.path.isabs(pattern):
        return f"'{pattern}' is absolute"
    joined = os.path.normpath(os.path.join(abs_path, pattern))
    try:
        inside = os.path.commonpath([joined, abs_path]) == abs_path
    except ValueError:
        # Mixed absolute/relative (or two Windows drives) — not inside.
        inside = False
    if inside:
        return None
    return f"'{pattern}' resolves outside it, to '{joined}'"


tag(list_files, Capability.READ)
tag(glob_files, Capability.READ)
