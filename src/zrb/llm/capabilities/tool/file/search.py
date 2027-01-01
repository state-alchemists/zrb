"""`Grep`: searches file contents for a regular expression, with context lines.

ripgrep when it is present and a bounded directory walk when it is not; a timeout
returns what was found so far. The sandbox gate and the default excludes are applied
here. Finding files by name is `Glob`'s job, and reading a range of one is `Read`'s.
"""

import fnmatch
import json
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from typing import Annotated, TypedDict

from pydantic import Field

from zrb.config.config import CFG
from zrb.llm.capabilities.permission import Capability, tag
from zrb.llm.capabilities.sandbox import (
    SandboxPolicy,
    get_effective_sandbox_policy,
    is_read_allowed,
    is_read_allowed_now,
    resolve_real,
    resolved_deny_read_roots,
)
from zrb.llm.capabilities.tool.file.listing import DEFAULT_EXCLUDED_PATTERNS
from zrb.llm.capabilities.tool.file.search_match import (  # noqa: F401
    MAX_MATCHES_PER_FILE,
    MAX_REGEX_LINE_LENGTH,
    MAX_SEARCH_FILE_BYTES,
    REGEX_WINDOW_OVERLAP,
    FileMatch,
    FileScanNotes,
    get_file_matches,
    is_searchable_file,
)
from zrb.llm.capabilities.tool.purpose import Purpose, requires_purpose
from zrb.llm.contracts.shared.ambient_state import resolve_worktree_path
from zrb.llm.contracts.shared.path_miss import describe_missing_path
from zrb.util.file import matches_any_pattern
from zrb.util.truncate import truncate_items

_OUTPUT_FULL_WARNING = (
    "Stopped scanning: the matches found so far fill the output budget, so "
    "more files may match. Narrow the pattern, path or file_pattern."
)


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
    """Searches inside files for a regular expression and returns matching lines
    with line numbers and context. To find files by name, use Glob. Binary files
    and files over 10 MB are skipped; long lines are cut at 1000 characters.

    No match only rules out that pattern. Before saying something is absent, or
    that a removal is complete, name the pattern and path you searched. Run
    several searches in one response.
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

    request = _SearchRequest(
        pattern=compiled,
        abs_path=abs_path,
        file_pattern=file_pattern,
        patterns_to_exclude=(
            exclude_patterns
            if exclude_patterns is not None
            else DEFAULT_EXCLUDED_PATTERNS
        ),
        case_sensitive=case_sensitive,
        context_lines=context_lines,
        files_only=files_only,
        timeout=timeout,
        start_time=start_time,
    )
    ripgrep_result = _search_with_ripgrep(request)
    if ripgrep_result is not None:
        return ripgrep_result
    return _search_with_os_walk(request)


def _path_not_found_message(path: str, abs_path: str) -> str:
    """Why *path* was not found, with the hint that fits how it was written.

    A relative path may be missing because it resolved against the wrong
    directory; an absolute one cannot be, so it is told where the path stops
    existing instead.
    """
    message = f"Path not found: {path} (resolved to {abs_path}). "
    hint = describe_missing_path(path, abs_path, is_read_allowed_now)
    hint = f"{hint} " if hint else ""
    if os.path.isabs(path):
        return (
            f"{message}[SYSTEM SUGGESTION]: {hint}the nearest directory that "
            f"exists is {_nearest_existing_parent(abs_path)}. Use LS on it to "
            "see what is there, then search under a path that exists."
        )
    return (
        f"{message}[SYSTEM SUGGESTION]: {hint}a relative path resolves "
        "against the current directory, not the project root. Use LS to see "
        "what is there, then search under a path that exists."
    )


def _nearest_existing_parent(abs_path: str) -> str:
    parent = os.path.dirname(abs_path)
    while parent and not os.path.isdir(parent) and parent != os.path.dirname(parent):
        parent = os.path.dirname(parent)
    return parent or os.sep


@dataclass(frozen=True)
class _SearchRequest:
    pattern: re.Pattern
    abs_path: str
    file_pattern: str
    patterns_to_exclude: list[str]
    case_sensitive: bool
    context_lines: int
    files_only: bool
    timeout: float
    start_time: float

    def is_timed_out(self) -> bool:
        return time.time() - self.start_time > self.timeout

    def timeout_warning(self) -> str:
        return f"Search timed out after {self.timeout} seconds."

    def create_tally(self) -> "_SearchTally":
        return _SearchTally(self.pattern, self.context_lines, self.files_only)


def _is_case_insensitive_path(path: str) -> bool:
    """Whether *path* sits on a case-insensitive volume."""
    swapped = path.swapcase()
    if swapped == path:
        return os.name == "nt"
    try:
        return os.stat(swapped).st_ino == os.stat(path).st_ino
    except OSError:
        return False


def _escape_rg_glob(rel: str) -> str:
    """Escape glob metacharacters in a relative path passed to ripgrep."""
    return re.sub(r"([*?\[\]{}])", r"[\1]", rel)


def _ripgrep_deny_globs(abs_path: str, policy: SandboxPolicy) -> list[str]:
    """Anchored ripgrep exclusions for deny-read roots strictly under *abs_path*."""
    if not policy.enabled or not os.path.isdir(abs_path):
        return []
    real_base = resolve_real(abs_path)
    flag = "--iglob" if _is_case_insensitive_path(real_base) else "--glob"
    globs: list[str] = []
    for denied in resolved_deny_read_roots(policy):
        if denied == real_base:
            continue
        try:
            if os.path.commonpath([real_base, denied]) != real_base:
                continue
        except ValueError:
            continue
        rel = os.path.relpath(denied, real_base).replace(os.sep, "/")
        escaped = _escape_rg_glob(rel)
        globs.extend([flag, f"!/{escaped}"])
        if os.path.isdir(denied):
            globs.extend([flag, f"!/{escaped}/**"])
    return globs


def _create_ripgrep_argv(
    request: _SearchRequest, policy: SandboxPolicy, is_dir: bool
) -> list[str]:
    """Assemble the ripgrep command line with case, glob, and sandbox exclusions."""
    rg_cmd = ["rg", "--files-with-matches", "--no-messages"]
    if not request.case_sensitive:
        rg_cmd.append("--ignore-case")
    if request.file_pattern:
        rg_cmd.extend(["--glob", request.file_pattern])
    for pat in request.patterns_to_exclude:
        rg_cmd.extend(["--glob", f"!{pat}"])
    rg_cmd.extend(_ripgrep_deny_globs(request.abs_path, policy))
    rg_target = "." if is_dir else request.abs_path
    rg_cmd.extend(["--", request.pattern.pattern, rg_target])
    return rg_cmd


def _search_with_ripgrep(request: _SearchRequest) -> dict[str, object] | None:
    """Match with ripgrep, then extract each file's matches in Python; None on failure."""
    if not shutil.which("rg"):
        return None

    policy = get_effective_sandbox_policy()
    if not is_read_allowed(request.abs_path, policy):
        tally = request.create_tally()
        tally.denied_count += 1
        return _create_search_output(
            tally, request, searched_file_count=0, warning=None
        )

    is_dir = os.path.isdir(request.abs_path)
    rg_cmd = _create_ripgrep_argv(request, policy, is_dir)
    try:
        proc = subprocess.run(
            rg_cmd,
            capture_output=True,
            text=True,
            timeout=request.timeout,
            cwd=request.abs_path if is_dir else None,
        )
    except (subprocess.TimeoutExpired, OSError):
        return None
    if proc.returncode == 2:
        return None

    tally = request.create_tally()
    warning: str | None = None
    for raw_path in (f.strip() for f in proc.stdout.splitlines() if f.strip()):
        file_path = (
            os.path.normpath(os.path.join(request.abs_path, raw_path))
            if is_dir
            else raw_path
        )
        # Each file is re-read and re-matched in Python, so the walk needs the
        # same deadline and budget as the os.walk fallback.
        if request.is_timed_out():
            warning = request.timeout_warning()
            break
        if tally.is_output_full():
            warning = _OUTPUT_FULL_WARNING
            break
        tally.scan(file_path, _get_relative_or_abs_path(file_path, os.getcwd()))
    return _create_search_output(
        tally, request, searched_file_count=None, warning=warning
    )


def _filter_walk_dirs(
    root: str,
    dirs: list[str],
    request: _SearchRequest,
    policy: SandboxPolicy,
) -> tuple[list[str], int]:
    """Prune hidden, excluded, and sandbox-denied subdirectories before descending."""
    kept: list[str] = []
    denied = 0
    for d in dirs:
        if d.startswith(".") or matches_any_pattern(d, request.patterns_to_exclude):
            continue
        if not is_read_allowed(os.path.join(root, d), policy):
            denied += 1
            continue
        kept.append(d)
    return kept, denied


def _search_with_os_walk(request: _SearchRequest) -> dict[str, object]:
    """Fallback search via os.walk (used when ripgrep is unavailable)."""
    tally = request.create_tally()
    policy = get_effective_sandbox_policy()
    if not is_read_allowed(request.abs_path, policy):
        tally.denied_count += 1
        return _create_search_output(
            tally, request, searched_file_count=0, warning=None
        )
    searched_file_count = 0
    warning: str | None = None

    for root, dirs, files in os.walk(request.abs_path):
        if request.is_timed_out():
            warning = request.timeout_warning()
            break
        dirs[:], denied_dirs = _filter_walk_dirs(root, dirs, request, policy)
        tally.denied_count += denied_dirs
        for filename in files:
            if request.is_timed_out():
                warning = request.timeout_warning()
                break
            if not _is_search_candidate(filename, request):
                continue
            file_path = os.path.join(root, filename)
            rel_file_path = _get_relative_or_abs_path(file_path, os.getcwd())
            if matches_any_pattern(rel_file_path, request.patterns_to_exclude):
                continue
            if tally.is_output_full():
                warning = _OUTPUT_FULL_WARNING
                break
            searched_file_count += 1
            tally.scan(file_path, rel_file_path)
        if warning:
            break

    return _create_search_output(
        tally, request, searched_file_count=searched_file_count, warning=warning
    )


def _is_search_candidate(filename: str, request: _SearchRequest) -> bool:
    """Whether a file of this name is searched: visible, not excluded, in the file pattern."""
    if filename.startswith(".") or matches_any_pattern(
        filename, request.patterns_to_exclude
    ):
        return False
    return not request.file_pattern or fnmatch.fnmatch(filename, request.file_pattern)


def _get_relative_or_abs_path(path: str, start: str) -> str:
    """`os.path.relpath`, falling back to the absolute path when *path* and
    *start* are on different Windows drives (`ValueError`) rather than
    crashing the whole search."""
    try:
        return os.path.relpath(path, start)
    except ValueError:
        return os.path.abspath(path)


def _create_search_output(
    tally: "_SearchTally",
    request: _SearchRequest,
    searched_file_count: int | None,
    warning: str | None,
) -> dict[str, object]:
    """Build the final search result dict from the accumulated tally."""
    results, truncation_notice = _truncate_file_results(tally.entries)
    result: dict[str, object] = {
        "files" if request.files_only else "results": results,
        "summary": _summarize_search(tally, request, searched_file_count),
    }
    if truncation_notice:
        result["truncation_notice"] = truncation_notice
    warning = _merge_skipped_warning(
        warning,
        tally.skipped_count,
        denied_count=tally.denied_count,
        unsearched_count=tally.unsearched_count,
        windowed_file_count=tally.windowed_file_count,
    )
    if warning:
        result["warning"] = warning
    return result


def _summarize_search(
    tally: "_SearchTally", request: _SearchRequest, searched_file_count: int | None
) -> str:
    searched = f" (searched {searched_file_count} files)" if searched_file_count else ""
    if tally.match_count == 0:
        return (
            f"No matches found for regex '{request.pattern.pattern}' in path "
            f"'{request.abs_path}'{searched}. "
            f"[SYSTEM SUGGESTION]: Try broadening your regex, removing the "
            f"file_pattern filter, or checking if you're searching in the correct directory."
        )
    return (
        f"Found {tally.match_count} matches in {tally.file_match_count} "
        f"files.{searched}"
    )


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


def _merge_skipped_warning(
    warning: str | None,
    skipped_count: int,
    denied_count: int = 0,
    unsearched_count: int = 0,
    windowed_file_count: int = 0,
) -> str | None:
    """Add a notice when unreadable or denied files make results incomplete."""
    notices = [warning] if warning else []
    if skipped_count > 0:
        notices.append(
            f"{skipped_count} file(s) were skipped because they could not be read "
            f"(permission denied, encoding error, or removed mid-scan); "
            f"results may be incomplete."
        )
    if unsearched_count > 0:
        notices.append(
            f"{unsearched_count} file(s) were not searched because they are binary, "
            f"over {MAX_SEARCH_FILE_BYTES // (1024 * 1024)} MB, or not regular "
            f"files; a match in them is not reported."
        )
    if windowed_file_count > 0:
        window_kib = MAX_REGEX_LINE_LENGTH // 1024
        notices.append(
            f"{windowed_file_count} file(s) had lines over {window_kib} KiB, "
            f"searched a window at a time; a match longer than "
            f"{REGEX_WINDOW_OVERLAP // 1024} KiB that crosses a window edge "
            f"would not be reported."
        )
    if denied_count > 0:
        notices.append(
            f"{denied_count} file(s) were excluded by the sandbox deny-read policy; "
            f"their content is not reported."
        )
    return " ".join(notices) or None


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
        self.unsearched_count = 0
        self.windowed_file_count = 0
        self.denied_count = 0
        self._output_chars = 0

    def is_output_full(self) -> bool:
        """Whether the entries already overflow the output budget.

        Later files could only be cut by `_truncate_file_results`, so scanning
        them is wasted work. Two entries are kept so truncation has a head.
        """
        return len(self.entries) >= 2 and self._output_chars > CFG.LLM_MAX_OUTPUT_CHARS

    def scan(self, file_path: str, rel_file_path: str) -> None:
        """Record *file_path*'s matches; an unreadable file counts as skipped."""
        matches = self._find_matches(file_path)
        if not matches:
            return
        self.file_match_count += 1
        # The per-file truncation marker has line_number 0.
        self.match_count += sum(1 for m in matches if m["line_number"] > 0)
        entry: SearchEntry = (
            rel_file_path
            if self._files_only
            else {"file": rel_file_path, "matches": matches}
        )
        self.entries.append(entry)
        self._output_chars += len(json.dumps(entry, default=str))

    def _find_matches(self, file_path: str) -> list[FileMatch]:
        """The matches in *file_path*; a file that cannot be searched is counted."""
        if not is_read_allowed(file_path, get_effective_sandbox_policy()):
            # The gate judged the directory this call was given, not every file
            # beneath it: a deny-read root under that directory, or a symlink
            # pointing into one, is refused here and its content never surfaces.
            self.denied_count += 1
            return []
        try:
            if not is_searchable_file(file_path):
                # Not "searched, nothing found": the result says so.
                self.unsearched_count += 1
                return []
            notes = FileScanNotes()
            matches = get_file_matches(
                file_path,
                self._pattern,
                context_lines=self._context_lines,
                prechecked=True,
                notes=notes,
            )
            if notes.binary or notes.grew:
                # A NUL past the sniffed head, or a file that outgrew the limit
                # after it was measured: it was read in part, not searched.
                self.unsearched_count += 1
                return []
            if notes.windowed:
                self.windowed_file_count += 1
            return matches
        except Exception as e:
            self.skipped_count += 1
            CFG.LOGGER.debug(f"file_search: skipped unreadable file {file_path}: {e}")
            return []


tag(search_files, Capability.READ)
