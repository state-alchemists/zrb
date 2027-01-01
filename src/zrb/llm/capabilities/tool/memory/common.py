"""The store transaction and the refusals every memory write shares.

A write prepares the store and takes its lock before it reads, so two sessions
revising one subject cannot drop each other's revision. A lock that is not free
in time and a store that cannot be written both come back as a sentence the
model can act on, rather than as an exception that takes the turn with it.
"""

from __future__ import annotations

from collections.abc import Callable

from zrb.config.config import CFG
from zrb.llm.contracts.memory import paths, store
from zrb.llm.contracts.memory.model import LINE_BREAKS
from zrb.util.file_lock import FileLockTimeout


def single_line_field_error(field_name: str, value: str | None) -> str | None:
    """Return why *value* cannot sit on one frontmatter line, or ``None``."""
    if value is not None and any(mark in value for mark in LINE_BREAKS):
        return (
            f"`{field_name}` is written on one frontmatter line and cannot "
            "hold a line break."
        )
    return None


def run_locked_write(write: Callable[[], str]) -> str:
    """Run *write* inside the store's lock, reporting a refused transaction."""
    try:
        paths.prepare()
        with store.locked():
            return write()
    except FileLockTimeout:
        return _busy_refusal()
    except OSError as e:
        return _unwritable_refusal(e)


def _busy_refusal() -> str:
    return (
        "[SYSTEM SUGGESTION]: another session is writing to memory right now and "
        f"the lock was not free within {CFG.LLM_MEMORY_LOCK_TIMEOUT}s. Nothing "
        "was written; retry once, and do not retry a third time."
    )


def _unwritable_refusal(error: OSError) -> str:
    """The store could not be read or written: say so, and carry on without it."""
    return (
        f"[SYSTEM SUGGESTION]: the memory store could not be written ({error}). "
        "Nothing was written. Do not retry: report it to the user and carry on "
        "without recording this."
    )
