"""The bounded walk behind `Glob`: which files under a directory match a pattern.

Matches are found without entering what the pattern can never reach, what is hidden
or excluded, or a symlink that loops back; the walk stops at an entry or time limit
and says so. The sandbox's deny-read roots are applied per match.
"""

import fnmatch
import os
import time

from zrb.llm.capabilities.sandbox import get_effective_sandbox_policy, is_read_allowed
from zrb.util.file import matches_any_pattern

# The walk stops at these limits instead of hanging on a huge tree.
MAX_GLOB_ENTRIES = 100_000
_MAX_GLOB_SECONDS = 30.0


def walk_glob_matches(
    abs_path: str,
    rel_pattern: str,
    patterns_to_exclude: list[str],
    include_hidden: bool,
) -> tuple[list[str], int, str | None]:
    """Walk *abs_path* matching *rel_pattern*, pruning excluded dirs and symlink loops.

    Returns the matches (relative to *abs_path*), how many the sandbox refused,
    and a warning when the walk stopped early.
    """
    raw_parts = [p for p in rel_pattern.replace("\\", "/").split("/") if p and p != "."]
    if not raw_parts:
        return [], 0, None
    # Split leading literal segments so `link/*` or `src/**/*.py` enters that
    # explicit prefix once without walking unrelated trees.
    prefix_length = next(
        (i for i, part in enumerate(raw_parts) if _has_glob_wildcard(part)),
        len(raw_parts),
    )
    literal_prefix = raw_parts[:prefix_length]
    tail_parts = _collapse_doublestars(raw_parts[prefix_length:])
    walk_root = os.path.join(abs_path, *literal_prefix)

    if not tail_parts:
        return _match_literal_path(
            walk_root, literal_prefix, patterns_to_exclude, include_hidden
        )
    if not os.path.isdir(walk_root):
        return [], 0, None
    if literal_prefix and _is_filtered_path(
        os.path.join(*literal_prefix), patterns_to_exclude, include_hidden
    ):
        return [], 0, None
    return _walk_tree(
        abs_path, walk_root, tail_parts, patterns_to_exclude, include_hidden
    )


def _has_glob_wildcard(segment: str) -> bool:
    return any(ch in segment for ch in ("*", "?", "["))


def _collapse_doublestars(parts: list[str]) -> tuple[str, ...]:
    """Collapse consecutive `**` segments so matching stays polynomial."""
    collapsed: list[str] = []
    for part in parts:
        if part == "**" and collapsed and collapsed[-1] == "**":
            continue
        collapsed.append(part)
    return tuple(collapsed)


def _match_literal_path(
    candidate: str,
    literal_parts: list[str],
    patterns_to_exclude: list[str],
    include_hidden: bool,
) -> tuple[list[str], int, str | None]:
    """The result for a pattern with no wildcard: one file, or nothing."""
    if not os.path.exists(candidate) or os.path.isdir(candidate):
        return [], 0, None
    rel_path = os.path.join(*literal_parts)
    if _is_filtered_path(rel_path, patterns_to_exclude, include_hidden):
        return [], 0, None
    if not is_read_allowed(candidate, get_effective_sandbox_policy()):
        return [], 1, None
    return [rel_path], 0, None


def _is_filtered_path(
    rel_path: str, patterns_to_exclude: list[str], include_hidden: bool
) -> bool:
    """Whether *rel_path* has a hidden part (unless allowed) or matches an exclusion."""
    if not include_hidden and any(
        part.startswith(".") for part in rel_path.split(os.sep)
    ):
        return True
    return matches_any_pattern(rel_path, patterns_to_exclude)


def _walk_tree(
    abs_path: str,
    walk_root: str,
    tail_parts: tuple[str, ...],
    patterns_to_exclude: list[str],
    include_hidden: bool,
) -> tuple[list[str], int, str | None]:
    """Collect files under *walk_root* that match *tail_parts*, within the walk limits."""
    policy = get_effective_sandbox_policy()
    tail_parts = _for_files_only(tail_parts)
    # Without `**` a match can sit only as deep as the pattern is long.
    max_depth = None if "**" in tail_parts else len(tail_parts) - 1
    deadline = time.monotonic() + _MAX_GLOB_SECONDS
    entries_seen = 0
    found_files: list[str] = []
    denied_count = 0

    for root, dirs, files in os.walk(walk_root, followlinks=True):
        if time.monotonic() > deadline:
            return found_files, denied_count, _glob_timeout_warning()
        rel_from_walk = os.path.relpath(root, walk_root)
        walk_parts = () if rel_from_walk == "." else tuple(rel_from_walk.split(os.sep))
        if max_depth is not None and len(walk_parts) >= max_depth:
            dirs[:] = []
        else:
            dirs[:] = _get_walkable_dirs(
                root,
                dirs,
                abs_path,
                walk_root,
                patterns_to_exclude,
                include_hidden,
                (walk_parts, tail_parts),
            )
        entries_seen, denied_added, warning = _collect_dir_matches(
            root=root,
            files=files,
            walk_parts=walk_parts,
            tail_parts=tail_parts,
            abs_path=abs_path,
            patterns_to_exclude=patterns_to_exclude,
            include_hidden=include_hidden,
            policy=policy,
            deadline=deadline,
            entries_seen=entries_seen,
            found_files=found_files,
        )
        denied_count += denied_added
        if warning is not None:
            return found_files, denied_count, warning
    return found_files, denied_count, None


def _for_files_only(pat_parts: tuple[str, ...]) -> tuple[str, ...]:
    """*pat_parts* as a pattern for files.

    A trailing `**` matches the directory itself as well as what is under it;
    files are only ever under it, as with `glob.glob(..., recursive=True)`.
    """
    if pat_parts and pat_parts[-1] == "**":
        return (*pat_parts, "*")
    return pat_parts


def _glob_timeout_warning() -> str:
    return (
        f"Glob search timed out after {_MAX_GLOB_SECONDS:g} seconds; "
        "results may be incomplete."
    )


def _get_walkable_dirs(
    root: str,
    dirs: list[str],
    abs_path: str,
    walk_root: str,
    patterns_to_exclude: list[str],
    include_hidden: bool,
    pattern_position: tuple[tuple[str, ...], tuple[str, ...]],
) -> list[str]:
    """The subdirectories of *root* worth entering: not hidden, excluded, a loop,
    or one the pattern can never match under.

    *pattern_position* is ``(walk_parts, tail_parts)``: where *root* sits below
    the walk root, and the pattern's segments. A directory the pattern's leading
    segments rule out (`s*` against `aaa`) is not entered, so an unrelated tree
    cannot use up the walk's limits before the match is reached.
    """
    walk_parts, tail_parts = pattern_position
    walkable: list[str] = []
    for d in dirs:
        dir_path = os.path.join(root, d)
        if not include_hidden and d.startswith("."):
            continue
        if matches_any_pattern(d, patterns_to_exclude) or matches_any_pattern(
            os.path.relpath(dir_path, abs_path), patterns_to_exclude
        ):
            continue
        if not _can_hold_match((*walk_parts, d), tail_parts):
            continue
        if _is_symlink_loop(dir_path, root, walk_root):
            continue
        walkable.append(d)
    return walkable


def _can_hold_match(dir_parts: tuple[str, ...], pat_parts: tuple[str, ...]) -> bool:
    """Whether a file under the directory *dir_parts* could match *pat_parts*.

    True while the directory's parts match a leading part of the pattern with
    something still left to match (the file's own name), or once a `**` is in
    play.
    """
    return any(_glob_states(dir_parts, pat_parts)[:-1])


def _is_symlink_loop(dir_path: str, root: str, walk_root: str) -> bool:
    """Whether entering the symlink *dir_path* would come back to a directory the
    walk is already inside.

    The walk is inside every directory from *walk_root* down to *root*, and a
    symlink along the way can lead off the real tree, so each of them is
    compared by its real path. A target that is one of them, or that holds one,
    closes a loop: entering it would reach that directory again. That catches
    two links that point at each other (`a/link -> ../b`, `b/link -> ../a`),
    which a comparison with the parent alone does not.
    """
    if not os.path.islink(dir_path):
        return False
    target = os.path.realpath(dir_path).rstrip(os.sep)
    return any(
        entered == target or entered.startswith(target + os.sep)
        for entered in _entered_real_paths(root, walk_root)
    )


def _entered_real_paths(root: str, walk_root: str) -> list[str]:
    """The real path of each directory from *walk_root* down to *root*."""
    relative = os.path.relpath(root, walk_root)
    prefix = walk_root
    entered = [os.path.realpath(prefix)]
    if relative != ".":
        for part in relative.split(os.sep):
            prefix = os.path.join(prefix, part)
            entered.append(os.path.realpath(prefix))
    return entered


def _collect_dir_matches(
    *,
    root: str,
    files: list[str],
    walk_parts: tuple[str, ...],
    tail_parts: tuple[str, ...],
    abs_path: str,
    patterns_to_exclude: list[str],
    include_hidden: bool,
    policy,
    deadline: float,
    entries_seen: int,
    found_files: list[str],
) -> tuple[int, int, str | None]:
    denied_count = 0
    for filename in files:
        entries_seen += 1
        if entries_seen > MAX_GLOB_ENTRIES:
            warning = (
                f"Glob search reached the {MAX_GLOB_ENTRIES}-entry limit; "
                "results may be incomplete."
            )
            return entries_seen, denied_count, warning
        if time.monotonic() > deadline:
            return entries_seen, denied_count, _glob_timeout_warning()
        if not _is_glob_match((*walk_parts, filename), tail_parts):
            continue
        candidate = os.path.join(root, filename)
        rel_path = os.path.relpath(candidate, abs_path)
        if os.path.isdir(candidate) or _is_filtered_path(
            rel_path, patterns_to_exclude, include_hidden
        ):
            continue
        if not is_read_allowed(candidate, policy):
            denied_count += 1
            continue
        found_files.append(rel_path)
    return entries_seen, denied_count, None


def _is_glob_match(path_parts: tuple[str, ...], pat_parts: tuple[str, ...]) -> bool:
    """Match *path_parts* against *pat_parts* with `**` spanning 0+ segments."""
    return _glob_states(path_parts, pat_parts)[-1]


def _glob_states(path_parts: tuple[str, ...], pat_parts: tuple[str, ...]) -> list[bool]:
    """For each prefix length of *pat_parts*, whether *path_parts* matches it."""
    n = len(path_parts)
    m = len(pat_parts)
    dp = [False] * (m + 1)
    dp[0] = True
    for j in range(1, m + 1):
        if pat_parts[j - 1] == "**":
            dp[j] = dp[j - 1]
    for i in range(1, n + 1):
        next_dp = [False] * (m + 1)
        part = path_parts[i - 1]
        for j in range(1, m + 1):
            pat = pat_parts[j - 1]
            if pat == "**":
                next_dp[j] = next_dp[j - 1] or dp[j]
            elif dp[j - 1] and fnmatch.fnmatch(part, pat):
                next_dp[j] = True
        dp = next_dp
    return dp
