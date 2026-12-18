"""`Grep`: searches file contents for a regular expression, with context lines.

ripgrep when it is present and a bounded directory walk when it is not; a timeout
returns what was found so far. The sandbox gate and the default excludes are applied
here. Finding files by name is `Glob`'s job, and reading a range of one is `Read`'s.
"""

import fnmatch
import os
import re
import shutil
import subprocess
import time
from typing import Annotated, TypedDict

from pydantic import Field

from zrb.config.config import CFG
from zrb.llm.capabilities.permission import Capability, tag
from zrb.llm.capabilities.sandbox import (
    get_effective_sandbox_policy,
    is_read_allowed,
)
from zrb.llm.capabilities.tool.file.listing import DEFAULT_EXCLUDED_PATTERNS
from zrb.llm.capabilities.tool.purpose import Purpose, requires_purpose
from zrb.llm.contracts.shared.ambient_state import resolve_worktree_path
from zrb.util.file import matches_any_pattern
from zrb.util.truncate import truncate_items, truncate_text

# Per-line snippet cap in search output (a single matched/context line).
_MAX_LINE_LENGTH = 1000
# Head-keep cap on the number of matches reported for one file.
MAX_MATCHES_PER_FILE = 100


class FileMatch(TypedDict):
    """One regex match, with the context lines around it.

    The per-file truncation marker is a match too, with ``line_number`` 0.
    """

    line_number: int
    line_content: str
    context_before: list[str]
    context_after: list[str]


class FileEntry(TypedDict):
    """One matching file, with every match found in it."""

    file: str
    matches: list[FileMatch]


#: One entry in the `results` list: a bare relative path when only file names
#: were asked for, or the file alongside its matches.
SearchEntry = str | FileEntry


@requires_purpose
def search_files(
    pattern: Annotated[
        str,
        Field(description=r"Regular expression (e.g. `def \w+`), not a glob."),
    ],
    path: Annotated[str, Field(description="Directory to search.")] = ".",
    file_pattern: Annotated[str, Field(description="Glob to restrict files.")] = "",
    exclude_patterns: Annotated[
        list[str] | None,
        Field(
            description="Globs to skip; default .git, node_modules, etc. [] skips none."
        ),
    ] = None,
    timeout: Annotated[
        float, Field(description="Seconds; then partial results.")
    ] = 30.0,
    context_lines: Annotated[int, Field(description="Lines around each match.")] = 2,
    files_only: Annotated[
        bool, Field(description="True returns only matching file names.")
    ] = False,
    case_sensitive: Annotated[bool, Field(description="False ignores case.")] = True,
    purpose: Purpose = "",
) -> dict[str, object]:
    """
    Searches file *contents* for a regular expression (to find files by name,
    use Glob). Results include line numbers and context; lines are truncated at
    1000 chars.

    No matches rules out the pattern, not the behavior. Before reporting that
    something is absent — or that a removal is complete — say which pattern and
    path you searched, so the claim carries its own evidence.

    Searching several patterns? Put every call in one response, not one call
    per round — unless System Context says this model cannot batch.
    """
    start_time = time.time()
    flags = 0 if case_sensitive else re.IGNORECASE
    try:
        compiled = re.compile(pattern, flags)
    except re.error as e:
        return {"error": f"Invalid regex pattern: {e}"}

    abs_path = resolve_worktree_path(path)
    if not os.path.exists(abs_path):
        return {"error": _path_not_found_message(path, abs_path)}

    patterns_to_exclude = (
        exclude_patterns if exclude_patterns is not None else DEFAULT_EXCLUDED_PATTERNS
    )

    rg_result = _search_with_ripgrep(
        pattern=compiled,
        regex=pattern,
        abs_path=abs_path,
        file_pattern=file_pattern,
        case_sensitive=case_sensitive,
        context_lines=context_lines,
        files_only=files_only,
        patterns_to_exclude=patterns_to_exclude,
        timeout=timeout,
    )
    if rg_result is not None:
        return rg_result

    return _search_with_os_walk(
        abs_path=abs_path,
        pattern=compiled,
        file_pattern=file_pattern,
        patterns_to_exclude=patterns_to_exclude,
        timeout=timeout,
        start_time=start_time,
        context_lines=context_lines,
        files_only=files_only,
    )


class _SearchTally:
    """Per-file results accumulated by both the ripgrep and os.walk paths."""

    def __init__(self, pattern: re.Pattern, context_lines: int, files_only: bool):
        self._pattern = pattern
        self._context_lines = context_lines
        self._files_only = files_only
        self.entries: list[SearchEntry] = []
        self.match_count = 0
        self.file_match_count = 0
        self.skipped_count = 0
        self.denied_count = 0

    def scan(self, file_path: str, rel_file_path: str) -> None:
        """Record *file_path*'s matches; an unreadable file counts as skipped."""
        if not is_read_allowed(file_path, get_effective_sandbox_policy()):
            # The gate judged the directory this call was given, not every file
            # beneath it: a deny-read root under that directory, or a symlink
            # pointing into one, is refused here and its content never surfaces.
            self.denied_count += 1
            return
        try:
            matches = get_file_matches(
                file_path, self._pattern, context_lines=self._context_lines
            )
        except Exception as e:
            self.skipped_count += 1
            CFG.LOGGER.debug(f"file_search: skipped unreadable file {file_path}: {e}")
            return
        if not matches:
            return
        self.file_match_count += 1
        # The per-file truncation marker has line_number 0.
        self.match_count += sum(1 for m in matches if m["line_number"] > 0)
        self.entries.append(
            rel_file_path
            if self._files_only
            else {"file": rel_file_path, "matches": matches}
        )


def get_file_matches(
    file_path: str,
    pattern: re.Pattern,
    context_lines: int = 2,
) -> list[FileMatch]:
    """Search for regex matches in a file with context."""

    def _truncate(s: str) -> str:
        out, _ = truncate_text(s.rstrip(), _MAX_LINE_LENGTH, keep="head")
        return out

    with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
        lines = f.readlines()
    matches = []
    for line_idx, line in enumerate(lines):
        if pattern.search(line):
            line_num = line_idx + 1
            context_start = max(0, line_idx - context_lines)
            context_end = min(len(lines), line_idx + context_lines + 1)

            match_data = {
                "line_number": line_num,
                "line_content": _truncate(line),
                "context_before": [
                    _truncate(lines[j]) for j in range(context_start, line_idx)
                ],
                "context_after": [
                    _truncate(lines[j]) for j in range(line_idx + 1, context_end)
                ],
            }
            matches.append(match_data)

    # Cap matches per file (head-keep) so one busy file can't dominate output.
    if len(matches) > MAX_MATCHES_PER_FILE:
        omitted = len(matches) - MAX_MATCHES_PER_FILE
        kept = matches[:MAX_MATCHES_PER_FILE]
        kept.append(
            {
                "line_number": 0,
                "line_content": (
                    f"[TRUNCATED {omitted} matches in this file. Showing first "
                    f"{MAX_MATCHES_PER_FILE}.]"
                ),
                "context_before": [],
                "context_after": [],
            }
        )
        return kept

    return matches


def _relpath_or_abs(path: str, start: str) -> str:
    """`os.path.relpath`, falling back to the absolute path when *path* and
    *start* are on different Windows drives (`ValueError`) rather than
    crashing the whole search."""
    try:
        return os.path.relpath(path, start)
    except ValueError:
        return os.path.abspath(path)


def _path_not_found_message(path: str, abs_path: str) -> str:
    """Why *path* was not found, with the hint that fits how it was written.

    A relative path may be missing because it resolved against the wrong
    directory; an absolute one cannot be, so it is told where the path stops
    existing instead.
    """
    message = f"Path not found: {path} (resolved to {abs_path}). "
    if os.path.isabs(path):
        return (
            f"{message}[SYSTEM SUGGESTION]: the nearest directory that exists "
            f"is {_nearest_existing_parent(abs_path)}. Use LS on it to see "
            "what is there, then search under a path that exists."
        )
    return (
        f"{message}[SYSTEM SUGGESTION]: a relative path resolves against the "
        "current directory, not the project root. Use LS to see "
        "what is there, then search under a path that exists."
    )


def _nearest_existing_parent(abs_path: str) -> str:
    parent = os.path.dirname(abs_path)
    while parent and not os.path.isdir(parent) and parent != os.path.dirname(parent):
        parent = os.path.dirname(parent)
    return parent or os.sep


def _truncate_file_results(
    results: list[SearchEntry],
) -> tuple[list[SearchEntry], str | None]:
    """Keep leading result files within the output budget."""
    kept, omitted = truncate_items(results, CFG.LLM_MAX_OUTPUT_CHARS)
    if omitted == 0:
        return results, None
    notice = (
        f"[TRUNCATED {omitted} result files. Showing first {len(kept)} "
        f"of {len(results)} files with matches.]"
    )
    return kept, notice


def _create_search_output(
    tally: _SearchTally,
    searched_file_count: int | None,
    regex: str,
    path: str,
    files_only: bool,
    warning: str | None = None,
) -> dict[str, object]:
    """Build the final search result dict from the accumulated tally."""
    results, truncation_notice = _truncate_file_results(tally.entries)
    searched = f" (searched {searched_file_count} files)" if searched_file_count else ""
    if tally.match_count == 0:
        summary = (
            f"No matches found for regex '{regex}' in path '{path}'{searched}. "
            f"[SYSTEM SUGGESTION]: Try broadening your regex, removing the "
            f"file_pattern filter, or checking if you're searching in the correct directory."
        )
    else:
        summary = (
            f"Found {tally.match_count} matches in {tally.file_match_count} "
            f"files.{searched}"
        )
    result: dict[str, object] = {
        "files" if files_only else "results": results,
        "summary": summary,
    }
    if truncation_notice:
        result["truncation_notice"] = truncation_notice
    warning = _merge_skipped_warning(
        warning, tally.skipped_count, denied_count=tally.denied_count
    )
    if warning:
        result["warning"] = warning
    return result


def _merge_skipped_warning(
    warning: str | None, skipped_count: int, denied_count: int = 0
) -> str | None:
    """Add a notice when unreadable or denied files make results incomplete."""
    if skipped_count > 0:
        notice = (
            f"{skipped_count} file(s) were skipped because they could not be read "
            f"(permission denied, encoding error, or removed mid-scan); "
            f"results may be incomplete."
        )
        warning = f"{warning} {notice}" if warning else notice
    if denied_count > 0:
        notice = (
            f"{denied_count} file(s) were excluded by the sandbox deny-read policy; "
            f"their content is not reported."
        )
        warning = f"{warning} {notice}" if warning else notice
    return warning


def _search_with_ripgrep(
    pattern: "re.Pattern",
    regex: str,
    abs_path: str,
    file_pattern: str,
    case_sensitive: bool,
    context_lines: int,
    files_only: bool,
    patterns_to_exclude: list[str],
    timeout: float,
) -> "dict[str, object] | None":
    """Use ripgrep to find matching files, then extract matches via Python. Returns None on failure."""
    if not shutil.which("rg"):
        return None

    rg_cmd = ["rg", "--files-with-matches", "--no-messages"]
    if not case_sensitive:
        rg_cmd.append("--ignore-case")
    if file_pattern:
        rg_cmd.extend(["--glob", file_pattern])
    for pat in patterns_to_exclude:
        rg_cmd.extend(["--glob", f"!{pat}"])
    rg_cmd.extend(["--", regex, abs_path])

    try:
        proc = subprocess.run(rg_cmd, capture_output=True, text=True, timeout=timeout)
    except (subprocess.TimeoutExpired, OSError):
        return None

    if proc.returncode == 2:
        return None

    matching_files = [f.strip() for f in proc.stdout.splitlines() if f.strip()]
    tally = _SearchTally(pattern, context_lines, files_only)
    for file_path in matching_files:
        tally.scan(file_path, _relpath_or_abs(file_path, os.getcwd()))
    return _create_search_output(
        tally,
        searched_file_count=None,
        regex=regex,
        path=abs_path,
        files_only=files_only,
    )


def _search_with_os_walk(
    abs_path: str,
    pattern: "re.Pattern",
    file_pattern: str,
    patterns_to_exclude: list[str],
    timeout: float,
    start_time: float,
    context_lines: int,
    files_only: bool,
) -> dict[str, object]:
    """Fallback search via os.walk (used when ripgrep is unavailable)."""
    tally = _SearchTally(pattern, context_lines, files_only)
    searched_file_count = 0
    warning: str | None = None

    for root, dirs, files in os.walk(abs_path):
        if time.time() - start_time > timeout:
            warning = f"Search timed out after {timeout} seconds."
            break
        dirs[:] = [
            d
            for d in dirs
            if not d.startswith(".") and not matches_any_pattern(d, patterns_to_exclude)
        ]
        for filename in files:
            if time.time() - start_time > timeout:
                warning = f"Search timed out after {timeout} seconds."
                break
            if filename.startswith("."):
                continue
            if matches_any_pattern(filename, patterns_to_exclude):
                continue
            if file_pattern and not fnmatch.fnmatch(filename, file_pattern):
                continue

            file_path = os.path.join(root, filename)
            rel_file_path = _relpath_or_abs(file_path, os.getcwd())
            if matches_any_pattern(rel_file_path, patterns_to_exclude):
                continue
            searched_file_count += 1
            tally.scan(file_path, rel_file_path)

    return _create_search_output(
        tally,
        searched_file_count=searched_file_count,
        regex=pattern.pattern,
        path=abs_path,
        files_only=files_only,
        warning=warning,
    )


tag(search_files, Capability.READ)
