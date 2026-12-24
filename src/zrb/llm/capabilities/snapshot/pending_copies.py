"""Rewind-history copies registered by `SnapshotManager.copy_history` and not
applied yet."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable

from zrb.llm.capabilities.snapshot.command import (
    SnapshotError,
    SnapshotTimeoutError,
    is_worker_cancelled,
)

logger = logging.getLogger(__name__)


class PendingCopies:
    """Target conversation -> source, applied in registration order by the
    first locked operation after. Registered from the caller's thread and
    applied from a worker's, so every access holds the lock."""

    def __init__(self):
        self._sources: dict[str, str] = {}
        self._lock = threading.Lock()

    def register(self, source: str, target: str) -> str | None:
        """Register the copy of *source* onto *target*; the conversation it
        will really copy from, or None when there is nothing to copy. A copy
        of a pending copy takes that copy's source."""
        with self._lock:
            origin = self._sources.get(source, source)
            if origin == target:
                return None
            self._sources.pop(target, None)  # re-registered: now last
            self._sources[target] = origin
            return origin

    def resolve_source(self, session: str) -> str:
        """The conversation whose history *session*'s list shows: the source
        of a copy to *session* not applied yet, else *session*."""
        with self._lock:
            return self._sources.get(session, session)

    def apply(self, copy: Callable[[str, str], None]) -> None:
        """Run `copy(source, target)` for each pending copy, in order.

        Each copy is forgotten as it lands, so a later failure cannot replay it.
        A copy git refuses is dropped with a warning; a timeout or cancellation
        stops the operation and keeps the copy."""
        with self._lock:
            pending = list(self._sources.items())
        for target, source in pending:
            try:
                copy(source, target)
            except SnapshotTimeoutError:
                raise
            except SnapshotError as e:
                if is_worker_cancelled():
                    raise
                logger.warning(
                    f"Dropping the rewind history copy {source} -> {target}: {e}"
                )
            self._forget(target, source)

    def _forget(self, target: str, source: str) -> None:
        with self._lock:
            # Unless registered again meanwhile, from another source.
            if self._sources.get(target) == source:
                del self._sources[target]
