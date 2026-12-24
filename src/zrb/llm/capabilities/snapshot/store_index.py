"""Bringing an index file to a directory's listing: the half of a snapshot that
reads the directory. `store.py` owns what is done with the index afterwards."""

from __future__ import annotations

import logging
import os
import shutil
import stat
import subprocess
import uuid
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from typing import Protocol

from zrb.config.config import CFG
from zrb.llm.capabilities.snapshot.command import SnapshotError, get_git_output
from zrb.llm.capabilities.snapshot.git_plumbing import (
    remove_if_present,
    resolve_workdir_path,
    write_lf_file,
)
from zrb.llm.capabilities.snapshot.listing import Listing, list_snapshot_paths

logger = logging.getLogger(__name__)


class IndexedStore(Protocol):
    """What the indexer asks of the store whose index it fills."""

    @property
    def git_dir(self) -> str: ...

    @property
    def work_tree(self) -> str: ...

    @property
    def index(self) -> str: ...

    def ensure(self, deadline: float | None = None) -> None: ...

    def git(
        self,
        args: list[str],
        index: str | None = None,
        stdin: str | None = None,
        deadline: float | None = None,
        errors: str = "surrogateescape",
    ) -> str: ...

    def run_git(
        self,
        args: list[str],
        index: str | None = None,
        stdin: str | None = None,
        deadline: float | None = None,
        errors: str = "surrogateescape",
    ) -> subprocess.CompletedProcess[str]: ...


@contextmanager
def operation_index(cache: str, from_cache: bool) -> Iterator[str]:
    """An index file for one operation. With *from_cache* it starts as a copy
    of the index at *cache* and replaces it when the operation succeeds;
    without, it starts empty and is discarded. It is deleted, with any lock a
    killed command left on it, however the operation ends."""
    index = f"{cache}.{uuid.uuid4().hex}"
    try:
        if from_cache and os.path.exists(cache):
            # With its timestamp: git re-hashes an entry as new as the
            # index file, which catches a file rewritten within the same
            # second at the same size. A fresh timestamp would vouch for
            # its stat data.
            shutil.copy2(cache, index)
        yield index
        if from_cache:
            _replace_cache(index, cache)
    finally:
        for leftover in (index, f"{index}.lock"):
            remove_if_present(leftover)


class DirectoryIndexer:
    """Fills an index with the files `listing.py` lists under a store's work
    tree. With *borrow_objects*, it also lets the store read the listed
    repositories' objects."""

    def __init__(
        self,
        store: IndexedStore,
        ignore_dirs: frozenset[str],
        exclude_paths: list[str],
        borrow_objects: bool,
    ):
        self._store = store
        self._workdir = store.work_tree
        self._ignore_dirs = ignore_dirs
        self._exclude_paths = exclude_paths
        self._borrow_objects = borrow_objects

    def index_directory(
        self, index: str, deadline: float | None
    ) -> tuple[Listing, list[str]]:
        """Bring *index* to the directory's current listing; return the
        listing and the files git could not read."""
        self._store.ensure(deadline)
        listing = self._leave_out_large_files(
            list_snapshot_paths(
                self._workdir, self._ignore_dirs, self._exclude_paths, deadline
            )
        )
        if self._borrow_objects:
            self._borrow_from(listing.repositories, deadline)
        self._drop_unlisted(set(listing.paths), index, deadline)
        return listing, self._add_readable(listing.paths, index, deadline)

    def _drop_unlisted(
        self, listed: set[str], index: str, deadline: float | None
    ) -> None:
        indexed = self._store.git(["ls-files", "-z"], index=index, deadline=deadline)
        unlisted = [path for path in indexed.split("\0") if path and path not in listed]
        if unlisted:
            self._update_index(["--force-remove"], unlisted, index, deadline)

    def _leave_out_large_files(self, listing: Listing) -> Listing:
        """Move each listed file larger than `CFG.LLM_SNAPSHOT_FILE_MAX_MB` from
        *listing*'s paths to what it left out, where a restore treats it as it
        does an ignored file: never written over, never removed."""
        max_bytes = CFG.LLM_SNAPSHOT_FILE_MAX_MB * 2**20
        large: set[str] = set()
        for path in listing.paths:
            try:
                info = os.lstat(resolve_workdir_path(self._workdir, path))
            except OSError:
                continue  # gone or unreadable: the index step decides
            if stat.S_ISREG(info.st_mode) and info.st_size > max_bytes:
                large.add(path)
        if large:
            listing.paths = [path for path in listing.paths if path not in large]
            listing.left_out.extend(sorted(large))
        return listing

    def _add_readable(
        self, paths: list[str], index: str, deadline: float | None
    ) -> list[str]:
        """Add *paths* to the index — `--remove` drops one deleted from disk —
        and return the ones left out because they cannot be read.

        `update-index` stops at the first file it cannot read, and its message
        is version-dependent and translated, so on failure the unreadable
        files are found by opening each one and the rest are fed again. A
        failure no unreadable file explains is raised. An unreadable file's
        cached entry is dropped too, so the snapshot holds no stale content."""
        unreadable: list[str] = []
        remaining = list(paths)
        while True:
            result = self._run_update_index(
                ["--add", "--remove"], remaining, index, deadline
            )
            if result.returncode == 0:
                break
            newly_unreadable = [
                path for path in remaining if not self._is_readable(path)
            ]
            if not newly_unreadable:
                raise _update_index_error(result)
            unreadable.extend(newly_unreadable)
            left_out = set(newly_unreadable)
            remaining = [path for path in remaining if path not in left_out]
        if unreadable:
            self._update_index(["--force-remove"], unreadable, index, deadline)
        return unreadable

    def _is_readable(self, path: str) -> bool:
        """Whether git can read *path* to hash it: a regular file it can
        open, a symlink (stored as its target's name), or a missing path
        (removed, not read). A FIFO, socket or device is none of these — git
        cannot store one — and is never opened: opening a FIFO blocks until
        something writes to it."""
        full = resolve_workdir_path(self._workdir, path)
        try:
            mode = os.lstat(full).st_mode
        except FileNotFoundError:
            return True
        except OSError:
            return False
        if stat.S_ISLNK(mode):
            return True
        if not stat.S_ISREG(mode):
            return False
        try:
            os.close(os.open(full, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)))
        except OSError:
            return False
        return True

    def _update_index(
        self, flags: list[str], paths: list[str], index: str, deadline: float | None
    ) -> None:
        result = self._run_update_index(flags, paths, index, deadline)
        if result.returncode != 0:
            raise _update_index_error(result)

    def _run_update_index(
        self, flags: list[str], paths: list[str], index: str, deadline: float | None
    ) -> subprocess.CompletedProcess[str]:
        return self._store.run_git(
            ["update-index", *flags, "-z", "--stdin"],
            index=index,
            stdin="".join(f"{path}\0" for path in paths),
            deadline=deadline,
        )

    def _borrow_from(self, repositories: Iterable[str], deadline: float | None) -> None:
        """Add each listed repository's object database to the store's
        alternates, keeping the ones already there: an earlier snapshot's
        objects must stay readable."""
        alternates = os.path.join(self._store.git_dir, "objects", "info", "alternates")
        known = _read_alternates(alternates)
        for base in repositories:
            where = resolve_workdir_path(self._workdir, base) if base else self._workdir
            objects = get_git_output(
                ["rev-parse", "--git-path", "objects"], where, deadline
            ).strip()
            path = os.path.normpath(os.path.join(where, objects))
            if path not in known:
                known.append(path)
        os.makedirs(os.path.dirname(alternates), exist_ok=True)
        write_lf_file(alternates, "".join(f"{path}\n" for path in known))


def _replace_cache(index: str, cache: str) -> None:
    try:
        os.replace(index, cache)
    except OSError as e:  # e.g. held open on Windows: a stale cache
        logger.debug(f"Could not update the snapshot index cache: {e}")


def _update_index_error(result: subprocess.CompletedProcess[str]) -> SnapshotError:
    return SnapshotError(f"git update-index failed: {result.stderr.strip()}")


def _read_alternates(path: str) -> list[str]:
    try:
        with open(path, encoding="utf-8") as f:
            return [line for line in f.read().splitlines() if line]
    except OSError:
        return []
