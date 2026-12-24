"""Low-level git tree/index parsing and atomic file helpers for snapshot stores."""

from __future__ import annotations

import os
import stat
import uuid
from collections.abc import Callable
from typing import Any

#: The mode of a tree entry that is a repository of its own: a submodule.
GITLINK_MODE = "160000"

_HEAD_PREFIX = "ref: "
_OBJECT_ID_LENGTHS = (40, 64)
_HEX = frozenset("0123456789abcdef")
_VERBATIM_PREFIX = "\\\\?\\"
_VERBATIM_UNC_PREFIX = "\\\\?\\UNC\\"


def is_repository(git_dir: str) -> bool:
    """Whether git accepts *git_dir* as a complete repository."""
    return (
        has_valid_head(git_dir)
        and os.path.isdir(os.path.join(git_dir, "objects"))
        and os.path.isdir(os.path.join(git_dir, "refs"))
    )


def plain_path(path: str) -> str:
    """Return *path* without Windows verbatim path prefixes."""
    if path.startswith(_VERBATIM_UNC_PREFIX):
        return "\\\\" + path[len(_VERBATIM_UNC_PREFIX) :]
    if path.startswith(_VERBATIM_PREFIX):
        return path[len(_VERBATIM_PREFIX) :]
    return path


def parse_tree_entries(listing: str) -> dict[str, tuple[str, str]]:
    """Parse ``ls-tree -r -z`` output into ``{path: (mode, sha)}``."""
    entries: dict[str, tuple[str, str]] = {}
    for line in listing.split("\0"):
        meta, _, path = line.partition("\t")
        if path:
            mode, _, sha = meta.split(" ")
            entries[path] = (mode, sha)
    return entries


def parse_tree_paths(listing: str) -> list[str]:
    """Parse ``ls-tree -r -z --name-only`` output into a list of paths."""
    return [path for path in listing.split("\0") if path]


def parse_index_entries(listing: str) -> dict[str, tuple[str, str]]:
    """Parse ``ls-files --stage -z`` output into ``{path: (mode, sha)}``."""
    entries: dict[str, tuple[str, str]] = {}
    for line in listing.split("\0"):
        meta, _, path = line.partition("\t")
        if path:
            mode, sha, _ = meta.split(" ")
            entries[path] = (mode, sha)
    return entries


def remove_read_only(fn: Callable[[str], Any], path: str, exc: Any) -> None:
    """``rmtree`` error handler that retries once after making *path* writable."""
    if isinstance(exc, FileNotFoundError):
        return
    try:
        os.chmod(path, stat.S_IWRITE)
        fn(path)
    except OSError:
        pass


def remove_if_present(path: str) -> None:
    """Remove *path* if it exists."""
    try:
        os.remove(path)
    except FileNotFoundError:
        pass


def resolve_workdir_path(workdir: str, rel: str) -> str:
    """*rel*, a `/`-separated snapshot path, as a path on this filesystem."""
    return os.path.join(workdir, *rel.split("/"))


def write_lf_file(path: str, content: str) -> None:
    """Write *content* with LF line endings so git reads it identically on Windows."""
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(content)


def write_if_changed(path: str, content: str) -> None:
    """Atomically write *content* to *path* only when its current contents differ."""
    try:
        with open(path, encoding="utf-8", newline="") as f:
            if f.read() == content:
                return
    except OSError:
        pass
    temporary = f"{path}.{uuid.uuid4().hex}"
    write_lf_file(temporary, content)
    os.replace(temporary, path)


def has_valid_head(git_dir: str) -> bool:
    """Whether *git_dir* holds a valid git HEAD ref or object id."""
    try:
        with open(os.path.join(git_dir, "HEAD"), encoding="utf-8") as f:
            head = f.readline().strip()
    except (OSError, UnicodeDecodeError):
        return False
    if head.startswith(_HEAD_PREFIX):
        return head[len(_HEAD_PREFIX) :].strip().startswith("refs/")
    return len(head) in _OBJECT_ID_LENGTHS and all(c in _HEX for c in head)
