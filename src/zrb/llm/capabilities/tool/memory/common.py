"""The store transaction and the refusals every memory write shares.

A write prepares the store and takes its lock before it reads, so two sessions
revising one subject cannot drop each other's revision. A lock that is not free
in time and a store that cannot be written both come back as a sentence the
model can act on, rather than as an exception that takes the turn with it.
"""

from __future__ import annotations

import os
from collections.abc import Callable

from zrb.config.config import CFG
from zrb.llm.contracts.memory import paths, store
from zrb.util.file_lock import FileLockTimeout


def run_locked_write(write: Callable[[], str]) -> str:
    """Run *write* inside the store's lock, reporting a refused transaction."""
    try:
        paths.prepare()
        with store.locked():
            return write()
    except FileLockTimeout:
        return _busy()
    except OSError as e:
        return _unwritable(e)


def restore_document(path: str, previous: str) -> None:
    """Put *path* back as it was, or remove it when it did not exist.

    Best effort: the write that failed is already being reported, and a restore
    that also fails must not replace the reason with a second one.
    """
    try:
        if previous:
            store.write_document(path, previous)
        elif os.path.exists(path):
            os.remove(path)
    except OSError:
        pass


def _busy() -> str:
    return (
        "[SYSTEM SUGGESTION]: another session is writing to memory right now and "
        f"the lock was not free within {CFG.LLM_MEMORY_LOCK_TIMEOUT}s. Nothing "
        "was written; retry once, and do not retry a third time."
    )


def _unwritable(error: OSError) -> str:
    """The store could not be read or written: say so, and carry on without it.

    A tool that raises takes the turn with it, and a memory that is unavailable is
    not a reason to lose an answer that was already composed.
    """
    return (
        f"[SYSTEM SUGGESTION]: the memory store could not be written ({error}). "
        "Nothing was written. Do not retry: report it to the user and carry on "
        "without recording this."
    )
