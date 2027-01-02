"""Cache-bearing IO helpers used by `InputCompleter`.

Loads shell history, Ollama model names, and a recursive file listing.
The two cached helpers take a small mutable cache dict so the caller
controls invalidation; this keeps `InputCompleter` ignorant of cache TTLs.

The file listing asks git first, so build output, coverage reports and
everything else a `.gitignore` names never crowd out the files a user means.
A directory outside a repository, or a machine without git, is walked instead.
"""

from __future__ import annotations

import os
import subprocess
import time
from collections.abc import Iterator
from typing import Any

from zrb.config.config import CFG

_CACHE_TTL_SECONDS = 30
_GIT_LIST_TIMEOUT_SECONDS = 5


def load_cmd_history() -> list[str]:
    """Load deduplicated shell history (zsh + bash). Most-recent last."""
    history_files = [
        os.path.expanduser("~/.bash_history"),
        os.path.expanduser("~/.zsh_history"),
    ]
    unique_cmds: dict[str, None] = {}

    for hist_file in history_files:
        if not os.path.exists(hist_file):
            continue
        try:
            with open(hist_file, "r", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    # zsh extended history: ": 1612345678:0;command"
                    if line.startswith(": ") and ";" in line:
                        parts = line.split(";", 1)
                        if len(parts) == 2:
                            line = parts[1]

                    if line:
                        # Bump to end so the most recent occurrence wins.
                        if line in unique_cmds:
                            del unique_cmds[line]
                        unique_cmds[line] = None
        except Exception as e:
            CFG.LOGGER.debug(f"Failed to read command history: {e}")

    return list(unique_cmds.keys())


def load_ollama_models(cache: dict[str, Any]) -> list[str]:
    """Return Ollama models prefixed with `ollama:`. Caches in `cache` for 30s."""
    now = time.time()
    if (
        cache.get("models") is not None
        and now - cache.get("time", 0) < _CACHE_TTL_SECONDS
    ):
        return cache["models"]

    models: list[str] = []
    try:
        result = subprocess.run(
            ["ollama", "ls"],
            capture_output=True,
            text=True,
            timeout=CFG.LLM_MODEL_FETCH_TIMEOUT / 1000,
        )
        if result.returncode == 0:
            lines = result.stdout.strip().split("\n")
            for line in lines[1:]:  # Skip header line
                parts = line.split()
                if parts:
                    models.append(f"ollama:{parts[0]}")
    except (subprocess.SubprocessError, FileNotFoundError, TimeoutError):
        pass

    cache["models"] = models
    cache["time"] = now
    return models


_SKIP_DIRS = ("node_modules", "__pycache__", "venv", ".venv")


def walk_recursive_files(
    root: str,
    limit: int,
    cache: dict[str, Any],
) -> list[str]:
    """Relative paths under `root`, up to `limit`. 30s cache.

    Git's listing when `root` is in a repository, so ignored paths are left out;
    a plain walk otherwise.
    """
    now = time.time()
    if (
        cache.get("files") is not None
        and now - cache.get("time", 0) < _CACHE_TTL_SECONDS
    ):
        return cache["files"]
    paths: list[str] = []
    try:
        for path in _iter_git_paths(root) or _iter_walked_paths(root):
            paths.append(path)
            if len(paths) >= limit:
                break
    except Exception as e:
        # Whatever was collected before the failure is still worth caching.
        CFG.LOGGER.debug(f"Failed to walk directory for completion: {e}")
    cache["files"] = paths
    cache["time"] = now
    return paths


def _iter_git_paths(root: str) -> "Iterator[str] | None":
    """Relative paths git lists under `root`, or None when git cannot say.

    Tracked and untracked files that no `.gitignore` excludes, with the
    directories that hold them. The same paths `_iter_walked_paths` would skip
    (hidden entries, `_SKIP_DIRS`) are skipped here too.
    """
    try:
        result = subprocess.run(
            ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
            cwd=root,
            capture_output=True,
            timeout=_GIT_LIST_TIMEOUT_SECONDS,
        )
    except (subprocess.SubprocessError, OSError):
        return None
    if result.returncode != 0:
        return None
    # Git writes UTF-8, and the locale codec `text=True` would pick is not UTF-8
    # on many Windows machines. A mangled name fails the `lexists` check below
    # and drops out of completion unseen, so decode as file names instead.
    return _iter_listed_paths(root, os.fsdecode(result.stdout).split("\0"))


def _iter_listed_paths(root: str, listed: list[str]) -> "Iterator[str]":
    """Directories first, then files, from git's `/`-separated file list."""
    cwd_is_hidden = _is_hidden_dir(root)
    directories: set[str] = set()
    files: list[str] = []
    for listed_path in listed:
        parts = listed_path.split("/")
        if not listed_path or _is_skipped(parts, cwd_is_hidden):
            continue
        on_disk = os.path.join(root, *parts)
        # A file git still lists but the working tree no longer has.
        if not os.path.lexists(on_disk):
            continue
        # A submodule is one entry to git, but a directory to the reader.
        is_directory = os.path.isdir(on_disk)
        for depth in range(1, len(parts) + is_directory):
            directories.add(os.path.join(*parts[:depth]) + os.sep)
        if not is_directory:
            files.append(os.path.join(*parts))
    yield from sorted(directories)
    yield from files


def _is_skipped(parts: list[str], cwd_is_hidden: bool) -> bool:
    if any(part in _SKIP_DIRS for part in parts[:-1]):
        return True
    return not cwd_is_hidden and any(part.startswith(".") for part in parts)


def _is_hidden_dir(root: str) -> bool:
    return os.path.basename(os.path.abspath(root)).startswith(".")


def _iter_walked_paths(root: str) -> "Iterator[str]":
    """Relative paths under `root`, directories first within each level.

    Hidden entries are skipped unless `root` is itself hidden — inside a
    dotted directory the user is plainly working on hidden files.
    """
    cwd_is_hidden = _is_hidden_dir(root)
    for dirpath, dirnames, filenames in os.walk(root):
        if not cwd_is_hidden:
            dirnames[:] = [d for d in dirnames if not d.startswith(".")]
        dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS]
        rel_dir = os.path.relpath(dirpath, root)
        if rel_dir == ".":
            rel_dir = ""
        for dirname in dirnames:
            yield os.path.join(rel_dir, dirname) + os.sep
        for filename in filenames:
            if not cwd_is_hidden and filename.startswith("."):
                continue
            yield os.path.join(rel_dir, filename)
