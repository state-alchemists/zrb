"""Snapshots of a working directory as git trees, kept in a private bare
repository whose work tree is the directory. Nothing is written into the
directory or into any repository under it.

`/rewind` (`llm/capabilities/snapshot/manager.py`) commits these trees into a persistent
store.

A snapshot holds exactly what `listing.py` lists, staged by `store_index.py`;
index entries the listing no longer returns are dropped first.

Each operation works on its own index file, so a lock a killed git command
leaves behind can never be another process's. The store's named index is only
a stat cache: an operation starts from a copy and replaces it when done.

A snapshot stores bytes exactly (`info/attributes` outranks `.gitattributes`
and disables eol conversion and filters, so a restore cannot write git-lfs
pointers), leaves out unreadable files and files over
`CFG.LLM_SNAPSHOT_FILE_MAX_MB`, and never holds the store itself.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterable

from zrb.llm.capabilities.snapshot.command import (
    SnapshotError,
    get_clean_env,
    get_git_output,
    run_git_binary,
    run_git_command,
)
from zrb.llm.capabilities.snapshot.git_plumbing import (
    GITLINK_MODE,
    has_valid_head,
    is_repository,
    parse_tree_entries,
    plain_path,
    remove_if_present,
    remove_read_only,
    resolve_workdir_path,
    write_if_changed,
    write_lf_file,
)
from zrb.llm.capabilities.snapshot.listing import (
    DEFAULT_IGNORE_DIRS,
    get_out_of_scope_paths,
)
from zrb.llm.capabilities.snapshot.store_index import (
    DirectoryIndexer,
    operation_index,
)
from zrb.llm.capabilities.snapshot.store_restore import TreeRestorer
from zrb.llm.capabilities.snapshot.store_snapshot import Snapshot
from zrb.llm.capabilities.snapshot.store_tree import TreeEditor, split_names

_BYTE_EXACT_ATTRIBUTES = "* -text -filter -ident -working-tree-encoding\n"

_IDENTITY_ENV = {
    "GIT_AUTHOR_NAME": "zrb-snapshot",
    "GIT_AUTHOR_EMAIL": "zrb-snapshot@local",
    "GIT_COMMITTER_NAME": "zrb-snapshot",
    "GIT_COMMITTER_EMAIL": "zrb-snapshot@local",
}

logger = logging.getLogger(__name__)


class SnapshotStore:
    """A private bare repository whose work tree is *workdir*.

    *index_name* names this user's index inside the store, so several can
    share one store without sharing a lock. *exclude_paths* are further
    absolute paths never to snapshot. With *borrow_objects*, the store reads
    the objects of every repository it lists as alternates instead of storing
    its own copy of every tracked file — only for a short-lived store, since a
    repository's garbage collection may prune what an old snapshot needs."""

    def __init__(
        self,
        git_dir: str,
        workdir: str,
        index_name: str = "index",
        ignore_dirs: Iterable[str] = DEFAULT_IGNORE_DIRS,
        exclude_paths: Iterable[str] = (),
        borrow_objects: bool = False,
    ):
        # Absolute: git runs with the work tree as its cwd.
        self._git_dir = plain_path(os.path.realpath(git_dir))
        self._workdir = plain_path(os.path.realpath(workdir))
        if _is_workdir_inside_git_dir(self._git_dir, self._workdir):
            # Deleting the store would delete the work tree with it.
            raise ValueError(
                f"A snapshot store cannot hold its own work tree: {self._git_dir}"
            )
        self._index_name = index_name
        self._ignore_dirs = frozenset(ignore_dirs)
        self._exclude_paths = [self._git_dir] + [
            plain_path(os.path.realpath(p)) for p in exclude_paths
        ]
        self._indexer = DirectoryIndexer(
            self, self._ignore_dirs, self._exclude_paths, borrow_objects
        )
        self._trees = TreeEditor(self)
        self._restorer = TreeRestorer(
            self, self._indexer, self._trees, self._ignore_dirs, self._exclude_paths
        )
        self._initialized = False

    @classmethod
    def create_temporary(
        cls,
        workdir: str,
        reading_from: str | None = None,
        deadline: float | None = None,
    ) -> "SnapshotStore":
        """A new store in an owner-only temporary directory, borrowing the
        listed repositories' objects. `delete` it when done.

        With *reading_from*, another store's directory, it also reads that
        store's objects and starts from a copy of its stat cache, so it can
        diff against that store's trees — without ever writing to it."""
        store = cls(
            tempfile.mkdtemp(prefix="zrb-snapshot-"), workdir, borrow_objects=True
        )
        if reading_from is not None:
            try:
                store.ensure(deadline)
                _read_from(store, reading_from)
            except BaseException:
                store.delete()
                raise
        return store

    @property
    def git_dir(self) -> str:
        return self._git_dir

    @property
    def index(self) -> str:
        return os.path.join(self._git_dir, self._index_name)

    @property
    def work_tree(self) -> str:
        """The snapshotted directory; snapshot paths are relative to it."""
        return self._workdir

    def delete(self) -> None:
        """Remove the store and every object its snapshots wrote.

        Read-only object files (which Windows refuses to delete) are made
        writable and retried. Idempotent and never raises, since every caller
        is a cleanup path; a store it could not fully remove is logged with
        its path, since it may hold copies of untracked files."""
        if not os.path.isdir(self._git_dir):
            return
        try:
            _remove_tree(self._git_dir)
        except OSError:
            pass  # whatever is left is reported below
        if os.path.exists(self._git_dir):
            logger.warning(
                "Could not delete snapshot store %s; it may hold copies of "
                "untracked files. Remove it by hand.",
                self._git_dir,
            )

    def ensure(self, deadline: float | None = None) -> None:
        """Create the store if needed and (re)write its attribute rules.
        Raises SnapshotError when git cannot set it up."""
        if self._initialized:
            return
        self._prepare_git_dir(deadline)
        # Owner-only, whatever the umask: the store holds copies of untracked
        # files. Applied on every open, so a store made under another umask is tightened.
        os.chmod(self._git_dir, 0o700)
        info = os.path.join(self._git_dir, "info")
        os.makedirs(info, exist_ok=True)
        # Only when it differs, and by rename: another process's snapshot may be
        # hashing under these rules right now, and an attributes file seen
        # empty mid-rewrite would let the project's filters (git-lfs) in.
        write_if_changed(os.path.join(info, "attributes"), _BYTE_EXACT_ATTRIBUTES)
        self._initialized = True

    def snapshot(self, deadline: float | None = None) -> Snapshot:
        """Snapshot the directory and write its tree. Raises
        `SnapshotBudgetError` when the directory holds too many files outside
        every repository."""
        with operation_index(self.index, from_cache=True) as index:
            listing, unreadable = self._indexer.index_directory(index, deadline)
            tree = self._trees.write_tree(index, deadline)
        # Sorted, so two snapshots of the same directory compare equal.
        return Snapshot(
            tree,
            tuple(sorted(unreadable)),
            tuple(sorted(listing.left_out)),
            tuple(sorted(listing.repositories)),
        )

    def restore(self, snapshot: Snapshot, deadline: float | None = None) -> list[str]:
        """Make the directory match *snapshot*, and return the paths it could
        not — empty when the directory now matches.

        Each path is decided by its state now:

        - listed and readable: rewritten to the snapshot's version, or, when
          the snapshot lacks it, removed only if the snapshot shows it did
          not exist then;
        - unreadable, or under a directory that cannot be read: left alone —
          its content is in no snapshot, so writing over it is irreversible;
        - ignored or excluded: left alone;
        - absent: recreated from the snapshot.

        A write the filesystem refuses does not stop the others; the paths
        left behind are returned, so restoring again finishes once the cause
        is gone. A failure before the write raises with nothing changed; one
        during it (a timeout) returns every path the restore meant to
        change."""
        return self._restorer.restore(snapshot, deadline)

    def diff(
        self, before: str, after: str, deadline: float | None = None
    ) -> tuple[list[str], str]:
        """The paths (relative to `work_tree`) that differ between two trees,
        and their unified diff.

        The paths are exact — NUL-separated, so git neither quotes an unusual
        name nor loses one to trimming — and without rename detection, so a
        renamed file's old path is listed too. The diff ignores the user's
        external diff tool and colour settings, and replaces undecodable bytes
        with U+FFFD: it goes to a model, which may reject lone surrogates."""
        diff = self.git(
            ["diff", "--no-ext-diff", "--no-color", before, after],
            deadline=deadline,
            errors="replace",
        )
        return self._trees.list_changed_paths(before, after, deadline), diff.strip()

    def create_tree_without(
        self, treeish: str, paths: Iterable[str], deadline: float | None = None
    ) -> str:
        """*treeish*'s tree with *paths* taken out."""
        return self._trees.edit(treeish, remove=sorted(paths), deadline=deadline)

    def create_repository_baseline(
        self,
        before: str,
        after: Snapshot,
        repository: str,
        fork: str,
        deadline: float | None = None,
    ) -> str:
        """*before* with the repository at *repository* — a path *before*
        does not hold — as its own checkout of *fork* left it, judged by the
        repository itself: each file it reports unchanged since *fork* as it
        is in *after*, each file it reports changed as *fork*'s content in the
        form its checkout writes (its end-of-line and smudge filters applied),
        and no file *fork* lacks. The diff from it to *after* then shows what
        changed since *fork*, whatever those filters make of the bytes on disk
        — a checkout under `core.autocrlf` is CRLF where the commit is LF. A
        changed file *after* lacks counts as deleted only while the listing
        would still take it; one it leaves out now — ignored since, or under
        an ignored directory — stays out of both."""
        where = resolve_workdir_path(self._workdir, repository)
        prefix = f"{repository}/"
        changed = split_names(
            get_git_output(
                ["diff", "--name-only", "-z", "--no-renames", fork], where, deadline
            )
        )
        forked = parse_tree_entries(
            get_git_output(["ls-tree", "-r", "-z", fork], where, deadline)
        )
        current = parse_tree_entries(
            self.git(
                ["ls-tree", "-r", "-z", after.tree, "--", repository],
                deadline=deadline,
            )
        )
        entries = _list_unchanged_entries(current, forked, set(changed), prefix)
        # A file *fork* lacks was added since: absent from the baseline, it
        # reads as added. A submodule is a repository of its own, with its own
        # baseline.
        existing = [
            rel
            for rel in sorted(changed)
            if rel in forked and forked[rel][0] != GITLINK_MODE
        ]
        entries += self._hash_changed_entries(
            where, fork, prefix, existing, forked, current, after, deadline
        )
        return self._trees.edit(before, add=entries, deadline=deadline)

    def git(
        self,
        args: list[str],
        index: str | None = None,
        stdin: str | None = None,
        deadline: float | None = None,
        errors: str = "surrogateescape",
    ) -> str:
        """Run a git command against the store; its stdout. Raises
        SnapshotError when it fails."""
        result = self.run_git(args, index, stdin, deadline, errors)
        if result.returncode != 0:
            raise SnapshotError(f"git {args[0]} failed: {result.stderr.strip()}")
        return result.stdout

    def run_git(
        self,
        args: list[str],
        index: str | None = None,
        stdin: str | None = None,
        deadline: float | None = None,
        errors: str = "surrogateescape",
    ) -> subprocess.CompletedProcess[str]:
        """Run a git command against the store, whatever its exit code."""
        argv, env = self._command(args, index, deadline)
        return run_git_command(
            argv, self._workdir, deadline, env, stdin, errors, f"git {args[0]}"
        )

    def _prepare_git_dir(self, deadline: float | None) -> None:
        """Make *git_dir* a repository git accepts, creating it or repairing it.

        Whether it is one is decided by git's own pieces, never by its
        `objects` directory alone: `git init` makes the directories first and
        writes `HEAD` after them, so a process killed in between leaves a
        store that looks set up and is not one."""
        os.makedirs(self._git_dir, mode=0o700, exist_ok=True)
        if is_repository(self._git_dir):
            return
        if not has_valid_head(self._git_dir):
            # `git init` leaves a HEAD it finds in place, so a half-written one
            # has to go before git can write a whole one.
            remove_if_present(os.path.join(self._git_dir, "HEAD"))
        get_git_output(["init", "-q", "--bare", self._git_dir], None, deadline)
        if not is_repository(self._git_dir):
            raise SnapshotError(f"git init left {self._git_dir} unusable")

    def _hash_changed_entries(
        self,
        where: str,
        fork: str,
        prefix: str,
        existing: list[str],
        forked: dict[str, tuple[str, str]],
        current: dict[str, tuple[str, str]],
        after: Snapshot,
        deadline: float | None,
    ) -> list[str]:
        """Index entries for the *existing* files changed since *fork*, as the
        checkout at *where* writes them. One *after* lacks was deleted —
        unless the listing leaves it out now, which would make it read as
        deleted while it is still there."""
        out_of_scope = get_out_of_scope_paths(
            self._workdir,
            [f"{prefix}{rel}" for rel in existing if f"{prefix}{rel}" not in current],
            list(after.repositories),
            self._ignore_dirs,
            self._exclude_paths,
            deadline,
        )
        entries = []
        for rel in existing:
            if f"{prefix}{rel}" not in out_of_scope:
                blob = self._hash_checkout(where, f"{fork}:{rel}", deadline)
                entries.append(f"{forked[rel][0]} {blob}\t{prefix}{rel}")
        return entries

    def _hash_checkout(self, repository: str, blob: str, deadline: float | None) -> str:
        """Store *blob* of the repository at *repository* as its checkout
        writes it — `cat-file --filters` applies the repository's own
        filters — and return its SHA in the store. *blob* is
        `<commit>:<path>`, the form `--filters` requires: it names the path
        whose `.gitattributes` choose the filters as well as the blob."""
        content = run_git_binary(
            ["git", "cat-file", "--filters", blob], repository, deadline
        )
        if content.returncode != 0:
            raise SnapshotError(f"git cat-file failed: {_decode_stderr(content)}")
        argv, env = self._command(
            ["hash-object", "-w", "--stdin", "--no-filters"], None, deadline
        )
        stored = run_git_binary(
            argv, self._workdir, deadline, env, content.stdout, "git hash-object"
        )
        if stored.returncode != 0:
            raise SnapshotError(f"git hash-object failed: {_decode_stderr(stored)}")
        return stored.stdout.decode("ascii").strip()

    def _command(
        self, args: list[str], index: str | None, deadline: float | None
    ) -> tuple[list[str], dict[str, str]]:
        self.ensure(deadline)
        env = {
            **get_clean_env(),
            **_IDENTITY_ENV,
            "GIT_INDEX_FILE": index or self.index,
        }
        argv = [
            "git",
            # A global `core.fsmonitor` would start a watcher daemon per store.
            "-c",
            "core.fsmonitor=false",
            f"--git-dir={self._git_dir}",
            f"--work-tree={self._workdir}",
            *args,
        ]
        return argv, env


def _is_workdir_inside_git_dir(git_dir: str, workdir: str) -> bool:
    try:
        return os.path.commonpath([git_dir, workdir]) == git_dir
    except ValueError:  # another drive on Windows
        return False


def _remove_tree(path: str) -> None:
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=remove_read_only)
    else:
        shutil.rmtree(
            path, onerror=lambda fn, target, info: remove_read_only(fn, target, info[1])
        )


def _decode_stderr(result: subprocess.CompletedProcess[bytes]) -> str:
    return result.stderr.decode("utf-8", "replace").strip()


def _list_unchanged_entries(
    current: dict[str, tuple[str, str]],
    forked: dict[str, tuple[str, str]],
    changed: set[str],
    prefix: str,
) -> list[str]:
    """Index entries for the files unchanged since the fork: exactly as they
    are now, so none can read as changed whatever the filters did to its
    bytes."""
    return [
        f"{mode} {sha}\t{path}"
        for path, (mode, sha) in current.items()
        if path[len(prefix) :] in forked and path[len(prefix) :] not in changed
    ]


def _read_from(store: SnapshotStore, other_git_dir: str) -> None:
    """Make *store* read *other_git_dir*'s objects, and start from a copy of
    its stat cache (with its timestamp: see `operation_index`)."""
    alternates = os.path.join(store.git_dir, "objects", "info", "alternates")
    os.makedirs(os.path.dirname(alternates), exist_ok=True)
    write_lf_file(
        alternates, os.path.join(os.path.realpath(other_git_dir), "objects") + "\n"
    )
    other_index = os.path.join(other_git_dir, "index")
    if os.path.exists(other_index):
        shutil.copy2(other_index, store.index)
