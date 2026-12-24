"""Git-backed snapshot manager for LLM rewind functionality.

Snapshots are commits of `SnapshotStore` trees (`llm/capabilities/snapshot/store.py`),
with the working directory as the store's work tree.

Layout: one store per working directory, ``<snapshot_dir>/<name>-<hash>.git``,
with its own objects (borrowing a repository's could lose a blob to its
`git gc`); one ref per conversation, ``refs/zrb/<name>-<hash>``, keyed by the
conversation name its chat history is saved under. The hashes keep names that
sanitize alike apart.

A commit's message records what its tree cannot hold (unreadable files, paths
left out, repositories listed); restore rebuilds the snapshot from it.

Every operation waits at most ``CFG.LLM_SNAPSHOT_LOCK_TIMEOUT`` for the store,
then runs within ``CFG.LLM_SNAPSHOT_OPERATION_TIMEOUT``, stopping at once when
its caller is cancelled. Housekeeping runs once per session: stale
conversations lose their history and ``git gc --auto`` packs the store.

Rewind turns itself off for the session when the directory cannot be
snapshotted at all: the snapshot directory is the working directory, the store
cannot be set up (not writable, git missing), or there are more loose files
than the listing's budget. Later operations do not retry.
"""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import threading
import time
from collections.abc import Callable, Coroutine
from typing import Any, TypeVar

from zrb.config.config import CFG
from zrb.llm.capabilities.snapshot.command import (
    SnapshotCancelledError,
    SnapshotError,
    SnapshotTimeoutError,
    is_worker_cancelled,
    run_in_worker,
)
from zrb.llm.capabilities.snapshot.commit_record import (
    create_commit_message,
    parse_commit_record,
    parse_commit_subject,
    parse_snapshot_log,
)
from zrb.llm.capabilities.snapshot.conversation_refs import (
    copy_history_ref,
    create_readable_key,
    delete_stale_refs,
    get_snapshot_ref,
    read_head,
)
from zrb.llm.capabilities.snapshot.git_plumbing import is_repository, plain_path
from zrb.llm.capabilities.snapshot.listing import (
    DEFAULT_IGNORE_DIRS,
    SnapshotBudgetError,
)
from zrb.llm.capabilities.snapshot.models import (
    LOOSE_SNAPSHOT_REASON,
    CommitResult,
    RestoreOutcome,
    Snapshot,
    SnapshotProgress,
    SnapshotProgressFn,
)
from zrb.llm.capabilities.snapshot.operation_lock import (  # noqa: F401
    OPERATION_LOCK_NAME,
    StoreBusy,
    hold_operation_lock,
)
from zrb.llm.capabilities.snapshot.pending_copies import PendingCopies
from zrb.llm.capabilities.snapshot.store import Snapshot as StoreSnapshot
from zrb.llm.capabilities.snapshot.store import SnapshotStore
from zrb.util.todo.duration import parse_duration

logger = logging.getLogger(__name__)

#: Why rewind is off when git is not on PATH. The init snapshot reports it
#: like any other reason; a UI may choose to stay quiet about this one.
GIT_MISSING_REASON = "git is not installed"

_T = TypeVar("_T")


class SnapshotManager:
    """Manages filesystem snapshots in a private git directory.

    *session_name* is the conversation's name or a callable returning it (so
    rewind follows `/load` and `/save`); each operation reads it once, at start.
    """

    #: Never snapshotted, never touched by restore, even inside a repository.
    DEFAULT_IGNORE_DIRS: frozenset[str] = DEFAULT_IGNORE_DIRS

    def __init__(
        self,
        snapshot_dir: str,
        session_name: "str | Callable[[], str]",
        workdir: str,
        ignore_dirs: "frozenset[str] | set[str] | None" = None,
        retention_seconds: int = 0,
    ):
        self._snapshot_dir = plain_path(os.path.realpath(snapshot_dir))
        self._workdir = plain_path(os.path.realpath(workdir))
        self._session_name = session_name
        self._ignore_dirs: frozenset[str] = (
            self.DEFAULT_IGNORE_DIRS if ignore_dirs is None else frozenset(ignore_dirs)
        )
        self._store: SnapshotStore | None = None
        self._store_lock = threading.Lock()
        self._pending_copies = PendingCopies()
        # 0 keeps every conversation's history.
        self._retention_seconds = retention_seconds
        self._unavailable = (
            _check_location(self._snapshot_dir, self._workdir) or _check_git()
        )
        # Orders this manager's snapshots, restores and history copies.
        self._lock = asyncio.Lock()

    @property
    def session_name(self) -> str:
        """The conversation whose rewind history operations use now."""
        name = self._session_name
        return name() if callable(name) else name

    @session_name.setter
    def session_name(self, value: str) -> None:
        self._session_name = value

    @property
    def unavailable_reason(self) -> str:
        """Why rewind is off for this session, or empty."""
        return self._unavailable

    async def take_snapshot(
        self, label: str, message_count: int | None = None
    ) -> str | None:
        """Snapshot the workdir and commit. Returns commit SHA or None on error.

        *message_count* is recorded so restore can rewind the conversation too.
        """
        if self._unavailable:
            return None
        session = self.session_name
        try:
            async with self._lock:
                commit = await run_in_worker(
                    self._run_locked, self._commit, session, label, message_count
                )
                return commit.sha
        except Exception as e:
            self._note_unavailable(e)
            logger.warning(f"Snapshot failed: {e}")
            return None

    async def take_init_snapshot(
        self, on_progress: SnapshotProgressFn | None = None
    ) -> str | None:
        """Take a baseline snapshot at session start (even of an empty workdir).

        *on_progress* receives `SnapshotProgress` events, ending with exactly one
        of "done", "up-to-date" or "error".
        """
        if self._unavailable:
            _report_progress(
                on_progress, SnapshotProgress("error", reason=self._unavailable)
            )
            return None
        session = self.session_name
        try:
            async with self._lock:
                existing_sha = await run_in_worker(
                    self._run_locked, self._head_sha, session
                )
                if existing_sha is not None:
                    await run_in_worker(self._run_locked, self._tidy, session)
                    _report_progress(on_progress, SnapshotProgress("up-to-date"))
                    return existing_sha
                commit = await self._commit_init(session, on_progress)
            _report_init_done(on_progress, commit)
            return commit.sha
        except Exception as e:
            self._note_unavailable(e)
            logger.warning(f"Init snapshot failed: {e}")
            reason = self._unavailable or str(e)
            _report_progress(on_progress, SnapshotProgress("error", reason=reason))
            return None

    def list_snapshots(self) -> list[Snapshot]:
        """Return the current conversation's snapshots, newest first."""
        if self._unavailable:
            return []
        deadline = _create_deadline()
        try:
            # Unlocked and never setting a store up, so the UI never waits on
            # another operation; the ref is read once and commits are immutable.
            store = self._find_store_to_read()
            session = self._pending_copies.resolve_source(self.session_name)
            head = None if store is None else read_head(store, session, deadline)
            if store is None or head is None:
                return []
            log = store.git(["log", "--format=%H|%ai|%s", head], deadline=deadline)
            return parse_snapshot_log(log)
        except Exception as e:
            self._note_unavailable(e)
            logger.warning(f"list_snapshots failed: {e}")
            return []

    async def restore_snapshot(self, sha: str) -> RestoreOutcome:
        """Restore workdir to the state captured at the given snapshot SHA."""
        if self._unavailable:
            return RestoreOutcome(restored=False)
        session = self.session_name
        try:
            async with self._lock:
                left_behind = await run_in_worker(
                    self._run_locked, self._restore, session, sha
                )
            return RestoreOutcome(restored=True, left_behind=tuple(left_behind))
        except Exception as e:
            self._note_unavailable(e)
            logger.warning(f"restore_snapshot failed: {e}")
            return RestoreOutcome(restored=False)

    def copy_history(self, source: str, target: str) -> Coroutine[Any, Any, None]:
        """Replace *target*'s rewind history with *source*'s (empty if *source* has none).

        Registered synchronously, so every later operation applies it first and
        no snapshot of *target* can land before it. The returned coroutine
        applies it now; left unawaited, the next operation does. A copy of a
        pending copy takes that copy's source. Pending copies live in memory
        only, and `list_snapshots` shows *target* the history it will receive.
        """
        if self._unavailable or source == target:
            return _do_nothing()
        origin = self._pending_copies.register(source, target)
        if origin is None:
            return _do_nothing()
        return self._land_copy(target, origin)

    async def _commit_init(
        self, session: str, on_progress: SnapshotProgressFn | None
    ) -> CommitResult:
        _report_progress(on_progress, SnapshotProgress("start"))
        commit = await run_in_worker(self._run_locked, self._commit, session, "init", 0)
        await run_in_worker(self._run_locked, self._tidy, session)
        return commit

    async def _land_copy(self, target: str, source: str) -> None:
        try:
            async with self._lock:
                await run_in_worker(self._run_locked, self._apply_pending_copies)
        except Exception as e:
            self._note_unavailable(e)
            logger.warning(f"copy_history({source} -> {target}) failed: {e}")

    def _note_unavailable(self, error: Exception) -> None:
        """Turn rewind off when *error* is permanent (over budget, or too slow to hash)."""
        if isinstance(error, SnapshotBudgetError):
            self._unavailable = str(error)
        elif isinstance(error, SnapshotTimeoutError):
            self._unavailable = (
                f"{self._workdir} is too large to snapshot in time ({error})"
            )

    def _run_locked(self, operation: Callable[..., _T], *args: Any) -> _T:
        """Run *operation* holding the store's file lock, after pending copies.

        The file lock excludes other managers and processes. The operation
        budget starts after the lock wait, so contention never spends it (running
        out turns rewind off).
        """
        store = self._get_store(_create_deadline())
        with hold_operation_lock(store):
            deadline = _create_deadline()
            self._apply_pending_copies(deadline)
            return operation(deadline, *args)

    def _get_store(self, deadline: float) -> SnapshotStore:
        """The working directory's store, set up on first use.

        A setup failure turns rewind off; a busy store or a cancelled caller
        does not. Setup holds the operation lock, since two concurrent
        `git init`s fail on each other's config lock."""
        with self._store_lock:
            if self._store is not None:
                return self._store
            git_dir = self._store_git_dir()
            try:
                store = self._create_store_object(git_dir)
                os.makedirs(git_dir, mode=0o700, exist_ok=True)  # holds the lock
                with hold_operation_lock(store):
                    store.ensure(deadline)
            except (StoreBusy, SnapshotCancelledError):
                raise
            except (OSError, ValueError, SnapshotError) as e:
                self._unavailable = f"the snapshot store {git_dir} is unusable: {e}"
                raise SnapshotError(self._unavailable) from e
            self._store = store
            return store

    def _store_git_dir(self) -> str:
        key = create_readable_key(os.path.basename(self._workdir), self._workdir)
        return os.path.join(self._snapshot_dir, f"{key}.git")

    def _create_store_object(self, git_dir: str) -> SnapshotStore:
        """The store at *git_dir*, not yet set up."""
        return SnapshotStore(
            git_dir,
            self._workdir,
            ignore_dirs=self._ignore_dirs,
            # A snapshot dir inside the directory holds other directories'
            # stores too; none of it belongs in a snapshot.
            exclude_paths=[self._snapshot_dir],
        )

    def _find_store_to_read(self) -> SnapshotStore | None:
        """The existing store, without setting one up, or None.

        Only a store git can use: one a killed setup left half-made holds no
        history to read, and the next operation sets it up again."""
        if self._store is not None:
            return self._store
        git_dir = self._store_git_dir()
        if not is_repository(git_dir):
            return None
        return self._create_store_object(git_dir)

    def _apply_pending_copies(self, deadline: float) -> None:
        self._pending_copies.apply(
            lambda source, target: self._copy_history(deadline, source, target)
        )

    def _copy_history(self, deadline: float, source: str, target: str) -> None:
        copy_history_ref(self._get_store(deadline), source, target, deadline)

    def _commit(
        self, deadline: float, session: str, label: str, message_count: int | None
    ) -> CommitResult:
        """Commit the workdir unless it matches HEAD."""
        store = self._get_store(deadline)
        snapshot = store.snapshot(deadline)
        head = self._head_sha(deadline, session)
        if head is not None and self._is_unchanged(
            deadline, head, snapshot, message_count
        ):
            return CommitResult(head, len(snapshot.unreadable), snapshot.repositories)
        parent = ["-p", head] if head else []
        message = create_commit_message(label, message_count, snapshot)
        # On stdin: the message may exceed a command-line argument's limit.
        sha = store.git(
            ["commit-tree", "--no-gpg-sign", snapshot.tree, *parent],
            stdin=message,
            deadline=deadline,
        ).strip()
        store.git(["update-ref", get_snapshot_ref(session), sha], deadline=deadline)
        return CommitResult(sha, len(snapshot.unreadable), snapshot.repositories)

    def _is_unchanged(
        self,
        deadline: float,
        head: str,
        snapshot: StoreSnapshot,
        message_count: int | None,
    ) -> bool:
        """Whether *head* already records *snapshot*. A commit is made anyway
        when only message_count advanced (restore reads it) or only the record
        changed (a newly ignored file could otherwise be removed by a rewind
        to this point)."""
        head_snapshot, head_subject = self._read_commit(deadline, head)
        _, head_message_count = parse_commit_subject(head_subject)
        return head_snapshot == snapshot and (
            message_count is None or head_message_count == message_count
        )

    def _head_sha(self, deadline: float, session: str) -> str | None:
        return read_head(self._get_store(deadline), session, deadline)

    def _read_commit(
        self, deadline: float, sha: str
    ) -> tuple[StoreSnapshot | None, str]:
        """The snapshot a commit records (None when its record is missing or
        malformed) and the commit's subject."""
        tree, _, message = (
            self._get_store(deadline)
            .git(["log", "-1", "--format=%T%n%B", sha], deadline=deadline)
            .partition("\n")
        )
        return parse_commit_record(tree, message), message.partition("\n")[0]

    def _restore(self, deadline: float, session: str, sha: str) -> list[str]:
        """Restore *sha*, move the conversation's ref back to it, and return
        the paths left behind."""
        store = self._get_store(deadline)
        self._check_is_own_snapshot(store, deadline, session, sha)
        snapshot, _ = self._read_commit(deadline, sha)
        if snapshot is None:
            # Without it, a file that did not exist is indistinguishable from one never seen.
            raise SnapshotError(f"{sha} has no readable record of what it left out")
        left_behind = store.restore(snapshot, deadline)
        try:
            store.git(["update-ref", get_snapshot_ref(session), sha], deadline=deadline)
        except SnapshotError as e:
            # Files are restored; the list just keeps the later snapshots.
            logger.warning(f"Could not move {session}'s rewind history back: {e}")
        return left_behind

    def _check_is_own_snapshot(
        self, store: SnapshotStore, deadline: float, session: str, sha: str
    ) -> None:
        """Raise unless *sha* is a snapshot of *session*'s own history, so
        files and history stay in step."""
        store.git(["cat-file", "-e", f"{sha}^{{commit}}"], deadline=deadline)
        ancestry = store.run_git(
            ["merge-base", "--is-ancestor", sha, get_snapshot_ref(session)],
            deadline=deadline,
        )
        if ancestry.returncode:
            raise SnapshotError(f"{sha} is not one of this conversation's snapshots")

    def _tidy(self, deadline: float, session: str) -> None:
        """Best-effort housekeeping: drop stale conversations' refs (never
        *session*'s), then `git gc --auto` detached."""
        store = self._get_store(deadline)
        try:
            if self._retention_seconds > 0:
                cutoff = time.time() - self._retention_seconds
                delete_stale_refs(store, cutoff, session, deadline)
            store.git(
                ["-c", "gc.autoDetach=true", "gc", "--auto", "--quiet"],
                deadline=deadline,
            )
        except SnapshotError as e:
            if is_worker_cancelled():
                raise
            logger.debug(f"Snapshot store housekeeping failed: {e}")


def get_rewind_retention() -> int:
    """How long a conversation's rewind history is kept, in seconds.

    Read from `CFG.LLM_SNAPSHOT_RETENTION` where the manager is built, so a
    value the duration grammar does not cover fails there and names the setting
    rather than reading as a shorter one. 0 keeps every history.
    """
    return parse_duration(
        CFG.LLM_SNAPSHOT_RETENTION, f"{CFG.ENV_PREFIX}_LLM_SNAPSHOT_RETENTION"
    )


def _check_location(snapshot_dir: str, workdir: str) -> str:
    """Why *snapshot_dir* cannot serve *workdir*, or empty.

    A snapshot dir inside *workdir* is excluded from snapshots; equal to it,
    that would exclude everything."""
    if snapshot_dir == workdir:
        return (
            f"the snapshot directory is the working directory itself "
            f"({workdir}); set LLM_SNAPSHOT_DIR elsewhere"
        )
    return ""


def _check_git() -> str:
    """Why git cannot run here, or empty."""
    return "" if shutil.which("git") else GIT_MISSING_REASON


def _create_deadline() -> float:
    """When an operation starting now must be done (CFG read per operation)."""
    return time.monotonic() + CFG.LLM_SNAPSHOT_OPERATION_TIMEOUT


async def _do_nothing() -> None:
    """What `copy_history` returns when there is nothing to copy."""


def _report_init_done(
    on_progress: SnapshotProgressFn | None, commit: CommitResult
) -> None:
    if "" not in commit.repositories:
        _report_progress(
            on_progress, SnapshotProgress("notice", reason=LOOSE_SNAPSHOT_REASON)
        )
    _report_progress(on_progress, SnapshotProgress("done", commit.skipped))


def _report_progress(
    on_progress: "SnapshotProgressFn | None", event: SnapshotProgress
) -> None:
    """Invoke a progress callback, never letting it break the snapshot."""
    if on_progress is None:
        return
    try:
        on_progress(event)
    except Exception as e:
        logger.debug(f"Snapshot progress callback failed: {e}")
