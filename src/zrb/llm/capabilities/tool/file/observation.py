"""Run-scoped tracking of which files' current content has been observed.

Lets Write/Edit/RM refuse to overwrite or remove what the current agent run
has not seen. Keyed by `get_current_agent_run_scope()` (per session, fresh per
delegation) in plain dicts, since a `ContextVar` value would not propagate
back from a sub-agent's task. In-memory, LRU-capped at `MAX_OBSERVED_SCOPES`;
eviction fails safe (the next overwrite asks for a fresh Read).
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import stat
import tempfile
from collections import OrderedDict, defaultdict
from collections.abc import Callable
from typing import TypeVar

from zrb.llm.contracts.shared.agent_state import get_current_agent_run_scope

_BucketT = TypeVar("_BucketT")

MAX_OBSERVED_SCOPES = 256

# The largest file Write and Edit load whole, as `Read` and `AnalyzeCode` do.
MAX_TEXT_FILE_BYTES = 10 * 1024 * 1024

# run_scope -> {abs_path: content_hash}, least-recently-used scope first.
_observed: OrderedDict[str, dict[str, str]] = OrderedDict()

# run_scope -> {abs paths shown in an LS/Glob result}, for `check_listed`.
_listed_paths: OrderedDict[str, set[str]] = OrderedDict()

# run_scope -> {dir abs path: hash of a shallow os.listdir}, for RM(recursive=True).
_listed_dirs: OrderedDict[str, dict[str, str]] = OrderedDict()

# run_scope -> {temp-directory paths a Shell command or its output named}, for
# `check_listed`; see `record_named_temp_paths`.
_named_temp_paths: OrderedDict[str, set[str]] = OrderedDict()

# run_scope -> {temp-directory path: file identity as a Shell command left it},
# for `check_observed`; see `promote_created_temp_paths`.
_created_temp_paths: OrderedDict[str, dict[str, tuple[int, ...]]] = OrderedDict()

# Held for a whole Write/Edit call to close the check-then-write race. Never
# evicted: that would void the exclusion.
_path_locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)


def path_write_lock(abs_path: str) -> asyncio.Lock:
    """The per-path lock serializing Write and Edit on *abs_path*."""
    return _path_locks[abs_path]


def record_observed(abs_path: str, content: str) -> None:
    """Record `content` as this run's knowledge of `abs_path`'s full current content."""
    scope = get_current_agent_run_scope()
    _bucket(_observed, scope, dict)[abs_path] = _hash(content)
    # A file tool that just read or wrote one of our temp files knows it as it
    # is now, so the created identity moves with it; otherwise our own Write
    # would make the next Shell command naming it disown it.
    created = _peek(_created_temp_paths, scope)
    key = _temp_path_key(os.path.normpath(abs_path))
    if created is not None and key in created:
        identity = _plain_file_identity(key)
        if identity is None:
            del created[key]
        else:
            created[key] = identity


def record_observed_binary(abs_path: str, data: bytes) -> None:
    """Record raw `data` as this run's knowledge of `abs_path`.

    For files whose content is not text (an image Read returned to the
    model). Only `check_listed` consumes the entry — `check_observed` refuses
    binary files for writing before it compares hashes — so the hash is of
    the bytes as read, with no text form to reconstruct.
    """
    scope = get_current_agent_run_scope()
    _bucket(_observed, scope, dict)[abs_path] = hashlib.sha256(data).hexdigest()


def record_listed(root_abs_path: str, shown_paths: list[str]) -> None:
    """Record an LS/Glob of `root_abs_path` that showed `shown_paths` (post-truncation).

    Directories between the root and each shown file are recorded too, since
    LS/Glob return only files.
    """
    scope = get_current_agent_run_scope()
    bucket = _bucket(_listed_paths, scope, set)
    bucket.add(root_abs_path)
    for path in shown_paths:
        bucket.add(path)
        parent = os.path.dirname(path)
        while parent.startswith(root_abs_path) and parent not in bucket:
            bucket.add(parent)
            parent = os.path.dirname(parent)
    try:
        snapshot = _hash("\n".join(sorted(os.listdir(root_abs_path))))
    except OSError:
        return
    _bucket(_listed_dirs, scope, dict)[root_abs_path] = snapshot


def check_loadable_file(abs_path: str) -> str | None:
    """A blocking error if `abs_path` is not a regular file of loadable size.

    Write and Edit read a file whole before changing it. A device or pipe would
    block that read for good, and a file past `MAX_TEXT_FILE_BYTES` would be held
    in memory several times over. A missing path is no error here: callers have
    their own message for it.
    """
    try:
        file_stat = os.stat(abs_path)
    except FileNotFoundError:
        return None
    except OSError as e:
        return f"Error: Could not stat {abs_path}: {e}."
    if not stat.S_ISREG(file_stat.st_mode):
        return (
            f"Error: {abs_path} is not a regular file.\n"
            "[SYSTEM SUGGESTION]: Use LS to find the file you meant."
        )
    if file_stat.st_size > MAX_TEXT_FILE_BYTES:
        return (
            f"Error: {abs_path} is too large to edit in place "
            f"({file_stat.st_size} bytes; the limit is {MAX_TEXT_FILE_BYTES}).\n"
            "[SYSTEM SUGGESTION]: Use Shell (sed, patch) for a change this "
            "size, or split the file."
        )
    return None


def check_writable_text(abs_path: str) -> str | None:
    """A blocking error if `abs_path` exists but cannot be rewritten as UTF-8 text.

    That is a file that is not a regular file of loadable size, or whose bytes
    are not valid UTF-8; `None` for a missing path.
    """
    unloadable = check_loadable_file(abs_path)
    if unloadable is not None:
        return unloadable
    try:
        with open(abs_path, "r", encoding="utf-8") as f:
            f.read()
    except FileNotFoundError:
        return None
    except UnicodeDecodeError:
        return _binary_refusal(abs_path)
    except OSError as e:
        return (
            f"Error: Could not read {abs_path}: {e}.\n"
            "[SYSTEM SUGGESTION]: Investigate the read failure before "
            "writing to the file."
        )
    return None


def check_observed(abs_path: str) -> str | None:
    """A blocking error unless this run observed `abs_path`'s current content.

    For overwriting an existing file; binary files are refused first. A plain
    temp-directory file this run's Shell command created is exempt (see
    `is_created_temp_path`): the agent made it, so its bytes are not unseen.
    """
    binary_block = check_writable_text(abs_path)
    if binary_block is not None:
        return binary_block
    if is_created_temp_path(abs_path):
        return None
    scope = get_current_agent_run_scope()
    bucket = _peek(_observed, scope)
    recorded = bucket.get(abs_path) if bucket is not None else None
    if recorded is None:
        return (
            f"Error: {abs_path} has not been read in this session.\n"
            "[SYSTEM SUGGESTION]: Read it first to see its current content, "
            "then retry the write."
        )
    try:
        with open(abs_path, "r", encoding="utf-8") as f:
            current = f.read()
    except Exception as e:
        return (
            f"Error: Could not verify the current content of {abs_path}: {e}.\n"
            "[SYSTEM SUGGESTION]: Investigate the read failure before "
            "overwriting the file."
        )
    if _hash(current) != recorded:
        return (
            f"Error: {abs_path} has changed since it was last read in this "
            "session.\n"
            "[SYSTEM SUGGESTION]: Read it again to see the current content, "
            "then retry the write if you still want to overwrite it."
        )
    return None


def record_named_temp_paths(command: str) -> set[str]:
    """Record each temp-directory path the agent's `command` names.

    A file a command wrote into the temp directory (a redirect, a download, a
    saved output) is one no file tool recorded, yet the agent named it, which is
    all the guard asks of a path: that the agent knows it is the one meant. A
    file some other process left there is named by nothing in this run, so it
    stays guarded. Only the command counts, never what it printed: output can
    carry text the agent did not choose, and naming a path is the agent's act.

    Returns the named paths that may become "created by the command": those
    absent now, plus those already created by an earlier command. Pass them to
    `promote_created_temp_paths` once the command has finished. Naming is not
    creating, so nothing is marked created here.
    """
    found = _named_paths(command)
    if not found:
        return set()
    keys = {_temp_path_key(os.path.normpath(path)) for path in found}
    # The name is not the place: `/tmp/../etc/hosts` and a `/tmp/link/hosts`
    # through a link to `/etc` both begin with the temp directory and end
    # outside it. Only a path whose resolved home is under a temp root counts.
    inside = {key for key in keys if _is_under_temp_root(key)}
    if not inside:
        return set()
    scope = get_current_agent_run_scope()
    _bucket(_named_temp_paths, scope, set).update(inside)
    known = _peek(_created_temp_paths, scope) or {}
    candidates: set[str] = set()
    for key in inside:
        if key in known:
            # Ours only while nothing else touched it since our last command:
            # a changed file is forgotten, not re-adopted by naming it again.
            if _plain_file_identity(key) == known[key]:
                candidates.add(key)
            else:
                del known[key]
        elif not os.path.lexists(key):
            candidates.add(key)
    return candidates


def promote_created_temp_paths(candidates: set[str]) -> None:
    """Mark each candidate the finished command left as a plain new file as created.

    A candidate that is now a regular, single-link file is recorded with its
    identity as the command left it; one that did not appear (the command only
    named it) is dropped. Anything that changes the file afterwards makes
    `is_created_temp_path` false, so a file another process wrote or replaced
    after the command is never mistaken for the agent's own.
    """
    if not candidates:
        return
    scope = get_current_agent_run_scope()
    for key in candidates:
        identity = _plain_file_identity(key)
        if identity is not None:
            _bucket(_created_temp_paths, scope, dict)[key] = identity


def is_named_temp_path(abs_path: str) -> bool:
    """Whether a Shell command or its output in this run named `abs_path`."""
    named = _peek(_named_temp_paths, get_current_agent_run_scope())
    return named is not None and _temp_path_key(os.path.normpath(abs_path)) in named


def is_created_temp_path(abs_path: str) -> bool:
    """Whether `abs_path` is a plain file this run's Shell command brought into being.

    True only for a temp-directory path that a finished Shell command left as a
    regular, unlinked file it had not found there (see
    `promote_created_temp_paths`), and whose identity (device, inode, mtime,
    size) is still what the command left. A file that was already there, one
    only named by a command, one changed or replaced since, a symlink or a hard
    link is never "created" and stays guarded.
    """
    created = _peek(_created_temp_paths, get_current_agent_run_scope())
    if created is None:
        return False
    recorded = created.get(_temp_path_key(os.path.normpath(abs_path)))
    return recorded is not None and _plain_file_identity(abs_path) == recorded


def _plain_file_identity(path: str) -> tuple[int, ...] | None:
    """(dev, inode, mtime_ns, size) of a regular single-link file, else `None`."""
    try:
        info = os.lstat(path)
    except OSError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        return None
    return (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size)


def check_listed(abs_path: str, *, recursive: bool) -> str | None:
    """A blocking error unless `abs_path` is confirmed for RM, else `None`.

    Non-recursive: a prior Read or LS/Glob appearance suffices, and so does a
    temp-directory path a Shell command named. Recursive:
    the directory itself must have been listed, and unchanged since.
    """
    scope = get_current_agent_run_scope()
    if not recursive:
        if is_named_temp_path(abs_path) and not _is_real_directory(abs_path):
            return None
        observed = _peek(_observed, scope)
        if observed is not None and abs_path in observed:
            return None
        listed = _peek(_listed_paths, scope)
        if listed is not None and abs_path in listed:
            return None
        return (
            f"Error: {abs_path} has not been read or listed in this session.\n"
            "[SYSTEM SUGGESTION]: Read it, or LS/Glob its parent directory, "
            "to confirm this is the path you mean, then retry."
        )
    dirs = _peek(_listed_dirs, scope)
    recorded = dirs.get(abs_path) if dirs is not None else None
    if recorded is None:
        return (
            f"Error: {abs_path} has not been listed in this session.\n"
            "[SYSTEM SUGGESTION]: LS or Glob this directory first to "
            "confirm what it contains, then retry the recursive removal."
        )
    try:
        current = _hash("\n".join(sorted(os.listdir(abs_path))))
    except OSError as e:
        return (
            f"Error: Could not verify {abs_path}'s current contents: {e}.\n"
            "[SYSTEM SUGGESTION]: Investigate before retrying the removal."
        )
    if current != recorded:
        return (
            f"Error: {abs_path}'s contents have changed since it was listed "
            "in this session.\n"
            "[SYSTEM SUGGESTION]: Run LS on it again to see what it now contains, "
            "then retry the removal if you still want to proceed."
        )
    return None


def record_seen(abs_path: str) -> None:
    """Record that `abs_path` (e.g. a Move's destination) was seen, for `check_listed`."""
    scope = get_current_agent_run_scope()
    _bucket(_listed_paths, scope, set).add(abs_path)


def clear_observed() -> None:
    """Clear all recorded state (test-isolation seam)."""
    _observed.clear()
    _listed_paths.clear()
    _listed_dirs.clear()
    _named_temp_paths.clear()
    _created_temp_paths.clear()


def _hash(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8", errors="surrogateescape")).hexdigest()


def _bucket(
    store: "OrderedDict[str, _BucketT]",
    scope: str,
    default_factory: Callable[[], _BucketT],
) -> _BucketT:
    """Get-or-create *scope*'s bucket, mark it MRU, and evict past the cap."""
    bucket = store.get(scope)
    if bucket is None:
        bucket = default_factory()
        store[scope] = bucket
    else:
        store.move_to_end(scope)
    while len(store) > MAX_OBSERVED_SCOPES:
        store.popitem(last=False)
    return bucket


def _peek(store: "OrderedDict[str, _BucketT]", scope: str) -> "_BucketT | None":
    """Look up *scope*'s bucket without creating one, marking it MRU if present."""
    bucket = store.get(scope)
    if bucket is not None:
        store.move_to_end(scope)
    return bucket


def _binary_refusal(abs_path: str) -> str:
    return (
        f"Error: {abs_path} is a binary file.\n"
        "[SYSTEM SUGGESTION]: Write outputs UTF-8 text only and cannot "
        "modify binary content — writing would corrupt it. Use a shell "
        "command or a tool suited to the file's format instead."
    )


def _temp_roots() -> set[str]:
    return {
        root
        for d in (tempfile.gettempdir(), "/tmp")
        for root in (d.rstrip("/"), os.path.realpath(d))
    }


def _is_under_temp_root(key: str) -> bool:
    for root in _temp_roots():
        real = os.path.normcase(os.path.realpath(root))
        try:
            if os.path.commonpath([key, real]) == real and key != real:
                return True
        except ValueError:  # different drives, or one path relative
            continue
    return False


def _temp_path_key(path: str) -> str:
    """`path` with its directory resolved and its own name kept, so `/tmp/x`
    and `/private/tmp/x` match while a symlink is judged as the link."""
    return os.path.normcase(
        os.path.join(os.path.realpath(os.path.dirname(path)), os.path.basename(path))
    )


def _temp_path_pattern() -> "re.Pattern[str]":
    """Matches a path under a temp root, written with either separator.

    A path may be single- or double-quoted, which is how a name with a space is
    written; a bare one ends at whitespace or a shell operator, and on POSIX may
    carry a backslash-escaped space.
    """
    roots = []
    for root in sorted(_temp_roots(), key=len, reverse=True):
        parts = [re.escape(part) for part in re.split(r"[\\/]", root)]
        roots.append(r"[\\/]".join(parts))
    under = rf"(?:{'|'.join(roots)})[\\/]"
    bare_char = r"[^\s'\"`<>|;&()]" if os.name == "nt" else r"(?:\\ |[^\s'\"`<>|;&()])"
    flags = re.IGNORECASE if os.name == "nt" else 0
    return re.compile(
        rf"'(?P<single>{under}[^'\n]+)'"
        rf'|"(?P<double>{under}[^"\n]+)"'
        rf"|(?P<bare>{under}{bare_char}+)",
        flags,
    )


def _named_paths(command: str) -> list[str]:
    """The temp-directory paths *command* names, quoting undone."""
    found = []
    for match in _temp_path_pattern().finditer(command):
        path = match.group("single") or match.group("double")
        found.append(path or match.group("bare").replace("\\ ", " "))
    return found


def _is_real_directory(abs_path: str) -> bool:
    return os.path.isdir(abs_path) and not os.path.islink(abs_path)
