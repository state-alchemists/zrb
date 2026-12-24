"""The values `SnapshotManager` hands to its callers: snapshots, restore
outcomes and init-snapshot progress."""

from __future__ import annotations

from collections.abc import Callable
from typing import NamedTuple


class SnapshotProgress(NamedTuple):
    """Progress event for `take_init_snapshot`; read fields by name.

    Stages:
      "start"      right before the working tree is hashed
      "notice"     optional, before "done": the snapshot is shallower than a
                   full tree, with the reason — see `LOOSE_SNAPSHOT_REASON`
      "done"       init commit exists; skipped counts files git could not read
      "up-to-date" session already has snapshots (resumed session)
      "error"      the snapshot failed, with or without a "start" before it;
                   reason is `unavailable_reason` when rewind is off for the
                   session, else the failure's text

    Every invocation ends with exactly one of the last three, with at most one
    "notice" before it. All events fire on the event-loop thread.
    """

    stage: str
    skipped: int = 0
    reason: str = ""


SnapshotProgressFn = Callable[[SnapshotProgress], None]

#: Said once when the directory is not in a git repository.
LOOSE_SNAPSHOT_REASON = (
    "no git repository here, so rewind covers the files in this directory and "
    "ignores .gitignore"
)


class Snapshot(NamedTuple):
    sha: str
    timestamp: str
    label: str
    message_count: int | None = None


class RestoreOutcome(NamedTuple):
    """What `restore_snapshot` did; truthy only when the restore ran."""

    #: Whether the restore ran. False: nothing was touched — an unknown
    #: commit, one outside this conversation's history, or rewind is off.
    restored: bool
    #: Paths the restore could not bring back (held open, no write permission).
    #: Restoring again finishes the job once the cause is gone.
    left_behind: tuple[str, ...] = ()

    def __bool__(self) -> bool:
        return self.restored


class CommitResult(NamedTuple):
    """What one commit of the workdir came to."""

    sha: str
    #: Files the store could not read, and so the commit does not hold.
    skipped: int
    #: The repositories the store listed for this directory; `""` is the
    #: directory itself. Without it, the store listed loose files.
    repositories: tuple[str, ...]
