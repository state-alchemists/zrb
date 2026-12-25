"""What to tell a model whose file tool named a path that does not exist.

A model names paths from memory: a note written before a restructure, a layout
it guessed, a relative path it meant against the project root while the process
stands in another directory. Telling it only "not found" costs a round of
guessing, so the hint says where the path probably is.

Two answers, the cheaper first. A relative path that exists under the project
root is reported, never read: the model decides whether that was the file it
meant. Otherwise the project tree is searched for names like the missing one.
The search is bounded in entries and in time, and never enters the directories
no one means to find a file in. It also shows only what `LS` and `Glob` show:
nothing hidden, nothing `.gitignore` excludes, nothing the caller's *is_readable*
refuses (the sandbox's deny-read roots), so a miss never lists a file the tools
would not.
"""

import os
import re
import time
from collections import deque
from collections.abc import Callable

from zrb.llm.contracts.shared.ambient_state import get_active_worktree
from zrb.llm.contracts.util.git import checkout_root
from zrb.llm.contracts.util.git_visible import git_visible_files
from zrb.util.match import fuzzy_match

MAX_SUGGESTIONS = 3
MAX_VISITED_ENTRIES = 20000
SEARCH_BUDGET_SECONDS = 0.3
# Path-looking tokens a claim is checked for, at most this many per claim.
MAX_CLAIM_PATH_CHECKS = 4
# A whole path-looking token: a Windows absolute path (`C:\a\b/c`, `C:/a`,
# `\\server\share\x`) or a run of path characters with a separator in it. It
# never starts inside a larger token or a URL: the character before it is not
# a path character, so `x/y.py` is not carved out of `C:\p\x/y.py`.
_PATH_TOKEN = re.compile(
    r"(?<![\w:/\\.~@-])(?:"
    r"(?:[A-Za-z]:[\\/]|\\\\[\w.$-]+[\\/])[\w.\-~$\\/]*"
    r"|(?:~|\.{1,2})?/?[\w.\-]+(?:/[\w.\-]+)+/?"
    r")"
)
_WINDOWS_ABSOLUTE = re.compile(r"[A-Za-z]:[\\/]|\\\\")
_PATH_SEPARATORS = re.compile(r"[\\/]+")
# A first path component ending in one of these reads as a host, not a directory.
_HOST_TLDS = frozenset(
    {"com", "org", "net", "io", "dev", "edu", "gov", "co", "ai", "me", "info", "xyz"}
)
# A fuzzy match on a shorter name than this is noise.
_MIN_FUZZY_NAME_LENGTH = 3

# Hidden directories (`.git`, `.venv`, ...) are refused by `_Visibility` already.
_SKIPPED_DIRS = frozenset(
    {
        "venv",
        "node_modules",
        "__pycache__",
        "site-packages",
    }
)


def describe_missing_path(
    path: str,
    abs_path: str,
    is_readable: Callable[[str], bool] | None = None,
) -> str:
    """A short hint for the missing *path* (resolved to *abs_path*), or `""`.

    The hint names an absolute path the model can pass to its next call, and
    only one the file tools would show: see *is_readable* on `find_similar_paths`.
    """
    root = project_root()
    is_visible = _Visibility(root, is_readable)
    relocated = _find_under_root(path, root)
    if relocated and relocated != abs_path and is_visible(relocated):
        return (
            f"It exists relative to the project root: {relocated} "
            "(not used; retry with that path if it is the one you meant)."
        )
    similar = _find_similar(abs_path, root, MAX_SUGGESTIONS, is_visible)
    if similar:
        return "Similar existing paths: " + ", ".join(similar) + "."
    return ""


def describe_missing_claim_paths(
    text: str, is_readable: Callable[[str], bool] | None = None
) -> str:
    """` (not found here: a/b, c/d)` for the paths *text* names that do not exist.

    A remembered claim can name a path from before a restructure, or from
    another checkout; the marker tells the reader to verify it rather than
    trust it. `""` when every path checked exists or none looks like a path.
    Only the first `MAX_CLAIM_PATH_CHECKS` path-looking tokens are checked,
    each with one `stat` call.

    A claim is untrusted text, so a path is only `stat`ed when it resolves
    (`..` and symlinks followed) beneath the project root and *is_readable*
    allows it. Any other path is left unmarked: whether it exists must not
    leak, or the marker would be an existence oracle for denied paths."""
    root = project_root()
    missing: list[str] = []
    for token in _path_tokens(text)[:MAX_CLAIM_PATH_CHECKS]:
        if _is_missing_here(token, root, is_readable) and token not in missing:
            missing.append(token)
    return f" (not found here: {', '.join(missing)})" if missing else ""


def project_root() -> str:
    """The checkout root of the active worktree or current directory.

    Falls back to that directory itself outside a git checkout."""
    base = get_active_worktree() or os.getcwd()
    return checkout_root(base) or base


def find_similar_paths(
    missing: str,
    root: str,
    limit: int = MAX_SUGGESTIONS,
    is_readable: Callable[[str], bool] | None = None,
) -> list[str]:
    """Up to *limit* existing paths under *root* named like *missing*'s basename.

    Exact basename first, then fuzzy matches; between equals, the one sharing
    more of the missing path's directory names ranks first. The walk is
    breadth-first and capped, so a huge tree costs a bounded wait.

    Hidden entries, what `.gitignore` excludes inside a git checkout, and any
    path *is_readable* refuses are neither suggested nor entered."""
    return _find_similar(missing, root, limit, _Visibility(root, is_readable))


def _find_similar(
    missing: str, root: str, limit: int, is_visible: "_Visibility"
) -> list[str]:
    name = os.path.basename(missing.rstrip(os.sep))
    if not name or not os.path.isdir(root):
        return []
    wanted_dirs = set(os.path.dirname(missing).split(os.sep)) - {""}
    ranked: list[tuple[tuple[int, int, float], str]] = []
    for found_dir, entry in _walk_entries(root, is_visible):
        match = _rank_name(entry, name)
        if match is None:
            continue
        shared = len(wanted_dirs & set(found_dir.split(os.sep)))
        tier, score = match
        ranked.append(((tier, -shared, score), os.path.join(found_dir, entry)))
    ranked.sort(key=lambda item: item[0])
    return [path for _, path in ranked[:limit]]


def _path_tokens(text: str) -> list[str]:
    """The tokens of *text* that read as file paths, not as `and/or` or a date.

    Neither a URL without its scheme (`github.com/acme/x`) nor a piece of a
    larger path is one."""
    candidates = (m.group(0).rstrip(".") for m in _PATH_TOKEN.finditer(text))
    return [token for token in candidates if _is_path_like(token)]


def _is_path_like(token: str) -> bool:
    if _WINDOWS_ABSOLUTE.match(token):
        return len([p for p in _PATH_SEPARATORS.split(token) if p]) >= 2
    segments = [p for p in token.split("/") if p]
    is_anchored = token.startswith(("/", "~", "."))
    if not _has_enough_segments(token, segments) or all(p.isdigit() for p in segments):
        return False
    if not is_anchored and _is_host(segments[0]):
        return False
    has_extension = "." in segments[-1].strip(".")
    return has_extension or is_anchored or len(segments) >= 3


def _has_enough_segments(token: str, segments: list[str]) -> bool:
    """A lone segment is a path only when rooted (`/etc`, `~`), not `./`."""
    return len(segments) >= 2 or (bool(segments) and token.startswith(("/", "~")))


def _is_host(component: str) -> bool:
    """Whether *component* reads as a hostname: `www.x.y` or `x.com`, not `a.b`."""
    labels = component.lower().split(".")
    return len(labels) >= 2 and (labels[0] == "www" or labels[-1] in _HOST_TLDS)


def _is_missing_here(
    token: str, root: str, is_readable: Callable[[str], bool] | None
) -> bool:
    """Whether *token* was checked, beneath *root*, and found absent."""
    expanded = os.path.expanduser(token)
    if _WINDOWS_ABSOLUTE.match(expanded) and not os.path.isabs(expanded):
        return False  # a Windows path on another OS lies outside any root
    if os.path.isabs(expanded):
        candidates = [expanded]
    elif get_active_worktree():
        # The worktree is where relative paths mean; the process's own directory
        # is the checkout it was opened to leave alone.
        candidates = [os.path.join(root, expanded)]
    else:
        candidates = [os.path.join(root, expanded), expanded]
    checked = False
    for candidate in candidates:
        resolved = _resolve_beneath(candidate, root)
        if resolved is None or (is_readable and not is_readable(resolved)):
            continue
        if os.path.exists(resolved):
            return False
        checked = True
    return checked


def _resolve_beneath(path: str, root: str) -> str | None:
    """The real path of *path* if it lies beneath *root*, else `None`.

    Containment is tested lexically first, so a path outside *root* is never
    touched, then again after symlinks resolve, so a link cannot lead out."""
    root_real = os.path.realpath(root)
    absolute = os.path.abspath(path)
    if not _is_within(absolute, os.path.abspath(root)):
        return None
    real = os.path.realpath(absolute)
    return real if _is_within(real, root_real) else None


def _is_within(path: str, root: str) -> bool:
    try:
        return os.path.commonpath([os.path.normcase(path), os.path.normcase(root)]) == (
            os.path.normcase(root)
        )
    except ValueError:  # another drive on Windows
        return False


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


class _Visibility:
    """Whether a path under *root* is one the file tools would show.

    Hidden parts, `.gitignore`d paths (as `git_visible_files` reports them, asked
    once and only when first needed) and paths *is_readable* refuses are not."""

    def __init__(self, root: str, is_readable: Callable[[str], bool] | None):
        self._root = root
        self._is_readable = is_readable
        self._shown: set[str] | None = None
        self._is_git_asked = False

    def __call__(self, path: str) -> bool:
        relative = os.path.relpath(path, self._root)
        if relative == os.curdir or relative.split(os.sep)[0] == os.pardir:
            return False
        if any(part.startswith(".") for part in relative.split(os.sep)):
            return False
        shown = self._git_shown()
        if shown is not None and relative not in shown:
            return False
        return self._is_readable is None or self._is_readable(path)

    def _git_shown(self) -> set[str] | None:
        """The files git lists and the directories holding them, or `None`."""
        if not self._is_git_asked:
            self._is_git_asked = True
            files = git_visible_files(self._root)
            if files is not None:
                self._shown = set(files)
                for file in files:
                    self._shown.update(_ancestors(file))
        return self._shown


def _ancestors(relative: str) -> list[str]:
    """`a`, `a/b` for `a/b/c`: each directory above a relative path."""
    parts = relative.split(os.sep)[:-1]
    return [os.sep.join(parts[:end]) for end in range(1, len(parts) + 1)]


def _walk_entries(root: str, is_visible: _Visibility):
    """`(directory, entry name)` for the tree under *root*, breadth-first.

    Stops at `MAX_VISITED_ENTRIES` entries or `SEARCH_BUDGET_SECONDS`;
    symlinks are not followed. An entry *is_visible* refuses is neither
    yielded nor, being a directory, entered."""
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
            if not is_visible(entry.path):
                continue
            yield current, entry.name
            if is_dir:
                queue.append(entry.path)
