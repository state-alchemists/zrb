"""The OS lock every operation on a rewind store holds, so managers and
processes sharing the store take turns."""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager

from zrb.config.config import CFG
from zrb.llm.capabilities.snapshot.command import (
    SnapshotCancelledError,
    SnapshotError,
    get_worker_cancel,
)
from zrb.llm.capabilities.snapshot.store import SnapshotStore
from zrb.util.file_lock import FileLockCancelled, FileLockTimeout, hold_file_lock

#: The file in a rewind store whose OS lock every operation on it holds.
OPERATION_LOCK_NAME = "zrb-operation.lock"


class StoreBusy(SnapshotError):
    """Another operation held the store past `CFG.LLM_SNAPSHOT_LOCK_TIMEOUT`."""


@contextmanager
def hold_operation_lock(store: SnapshotStore) -> Iterator[None]:
    """Hold the store's operation lock, waiting at most
    `CFG.LLM_SNAPSHOT_LOCK_TIMEOUT`, and giving up at once when the operation's
    caller was cancelled."""
    path = os.path.join(store.git_dir, OPERATION_LOCK_NAME)
    try:
        with hold_file_lock(
            path, CFG.LLM_SNAPSHOT_LOCK_TIMEOUT, cancel=get_worker_cancel()
        ):
            yield
    except FileLockTimeout as e:
        raise StoreBusy(f"the snapshot store is busy: {e}") from e
    except FileLockCancelled as e:
        raise SnapshotCancelledError(
            f"cancelled while waiting for the snapshot store: {e}"
        ) from e
