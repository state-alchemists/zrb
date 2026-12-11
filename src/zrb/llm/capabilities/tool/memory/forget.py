"""The retire tool: keep the file, record the reason, and drop the claim's place.

A fact leaves the core on the next write, which is what makes forgetting visible
in the prompt rather than only in the file. A diary entry is only ever retired as
`wrong`, and a failed core write restores the fact so the reply and the store
agree.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import Field

from zrb.llm.capabilities.tool.memory.common import restore_document, run_locked_write
from zrb.llm.capabilities.tool.purpose import Purpose, requires_purpose
from zrb.llm.contracts.memory import paths, store
from zrb.llm.contracts.memory.model import (
    KIND_DIARY,
    STATUS_RETIRED,
    Diary,
    Fact,
    date_error,
    id_error,
    reason_error,
)
from zrb.llm.contracts.shared.usage_log import current_component


@requires_purpose
def forget(
    id: Annotated[
        str,
        Field(description="The subject id (or a diary date) to retire."),
    ],
    reason: Annotated[
        str,
        Field(
            description=(
                "wrong (it was never true), stale (it stopped being true), or "
                "done (a loop is closed). A diary entry is only ever `wrong`."
            )
        ),
    ],
    purpose: Purpose = "",
) -> str:
    """Retires a claim without deleting it.

    The file stays, with its reason and the date, so "what did I believe, and why
    did I stop" stays answerable through `SearchMemory(scope='retired')`. A retired
    fact leaves the core on the next write, which is what makes forgetting visible
    in the prompt rather than only in the file.

    `done` closes an open loop, so use it when the thing you owed is finished.
    """
    wanted_reason = reason.strip().lower()
    id = id.strip()
    if id_error(id) is not None and date_error(id) is not None:
        return (
            f"{id!r} is neither a subject id nor a diary date, and an id becomes "
            "a file name. [SYSTEM SUGGESTION]: search for the subject and pass "
            "the id it reports; nothing was written."
        )
    return run_locked_write(lambda: _forget_locked(id, wanted_reason))


def _forget_locked(fact_id: str, reason: str) -> str:
    fact = store.load_fact(fact_id, include_retired=True)
    if fact is not None:
        problem = reason_error(reason, fact.kind)
        if problem:
            return f"{problem} [SYSTEM SUGGESTION]: nothing was written."
        path = paths.fact_path(fact.id)
        previous = store.read_document(path)
        _retire(fact, reason)
        try:
            store.write_core()
        except OSError:
            # A retirement the core cannot reflect is not a retirement: the claim
            # would stay in every future block while the file said otherwise.
            restore_document(path, previous)
            raise
        store.git_commit(f"forget: {fact.id} ({reason})")
        return (
            f"Forgot {fact.id} ({reason}). The file stays; `scope='retired'` finds it."
        )
    entry = store.load_diary(fact_id)
    if entry is not None:
        problem = reason_error(reason, KIND_DIARY)
        if problem:
            return f"{problem} [SYSTEM SUGGESTION]: nothing was written."
        _retire(entry, reason)
        store.git_commit(f"forget: {entry.id} ({reason})")
        return f"Forgot diary {entry.id} ({reason})."
    return (
        f"Nothing is remembered under {fact_id!r}. [SYSTEM SUGGESTION]: search "
        "for the subject before forgetting it; an id is a subject, not a title."
    )


def _retire(entry: Fact | Diary, reason: str) -> None:
    """Mark *entry* retired, and name who did it when it is a fact.

    `retired_by` is read rather than passed: the writer of the call is the
    component that is running, so a hook's retirement is stamped `hook_agent`
    without the hook saying so, and the count that separates the reviewer's
    closings from a conversation's own becomes a query over the files. A diary
    is refused the field — a day is retired only as `wrong`, and "who thought
    so" is not the number this answers.
    """
    entry.status = STATUS_RETIRED
    entry.reason = reason
    entry.retired_on = store.today()
    entry.updated = store.now()
    if isinstance(entry, Diary):
        store.save_diary(entry)
        return
    entry.retired_by = current_component()
    store.save_fact(entry)
