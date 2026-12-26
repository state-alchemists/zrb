"""The turns waiting for a memory review, kept on disk so they outlive the process.

One file per conversation, `<store>/.state/pending/<key>.json` (`paths.pending_path`).
`.state/` is the machine's bookkeeping: git ignores it, so a queue write is a
file replaced atomically (`store.write_document`) and never a commit.

Every change is one transaction under the store's lock: take the lock, read the
file, change it, write it back (`open_queue`). `collect_turn` appending while a
review settles, or another process reading the same queue, is the normal case.

A turn stays in the file until a review that read it has finished. A review
*claims* its turns first: the claim names the process (`_process_claim`) and
spends one of the turn's `MAX_REVIEW_ATTEMPTS`, both written before the review
starts. Another review skips a turn whose claim names a process that is still
running, so no turn is read twice at once; a claim whose process has died is
nobody's, so a killed review leaves its turns to the next one with the attempt
already counted. That count is what stops a turn whose review never finishes
from being paid for on every start for good.
"""

from __future__ import annotations

import json
import logging
import os
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field

import psutil

from zrb.llm.contracts.memory import paths, store
from zrb.llm.contracts.types import ModelMessagesTypeAdapter

logger = logging.getLogger(__name__)

# How many reviews a turn is given before it is dropped: the first, and one more
# after a timeout, a failure or a killed process. A third would pay the same
# transcript again for a review that has twice not finished.
MAX_REVIEW_ATTEMPTS = 2

# How far a running process's start time may drift from the one its claim
# recorded and still be the same process. A reused pid starts later than that.
_START_TIME_TOLERANCE_SECONDS = 1.0


@dataclass
class PendingTurn:
    """One completed turn waiting for its review: the messages and when it ran."""

    messages: list
    started_at: str | None
    ended_at: str | None
    # Reviews of this turn that were started and have not finished.
    attempts: int = 0
    # The process whose review holds the turn now, or `None` when it waits.
    claim: str | None = None
    id: str = field(default_factory=lambda: uuid.uuid4().hex)

    @property
    def day(self) -> str:
        """The date the turn ended on, as the note files it (`YYYY-MM-DD`)."""
        return (self.ended_at or "")[:10]


@dataclass
class PendingQueue:
    """One conversation's waiting turns, oldest first, as `open_queue` read them."""

    key: str
    # The conversation's display name, for a review that runs outside it.
    name: str = ""
    turns: list[PendingTurn] = field(default_factory=list)
    # The process that last queued a turn here, while the conversation runs in
    # it: cleared on its `SessionEnd`, so a process that outlives the
    # conversation (a web server) does not keep its queue from a replay.
    owner: str | None = None
    # The directory the conversation ran in, for a review that runs elsewhere.
    cwd: str = ""

    @property
    def is_owned_elsewhere(self) -> bool:
        """Whether another running process is this conversation's, and may review it."""
        return self.owner != _process_claim() and _is_claim_live(self.owner)

    def take_ownership(self) -> None:
        """Name this process as the conversation's: it queues turns here now."""
        self.owner = _process_claim()

    def release_ownership(self) -> None:
        """The conversation has ended in this process: any session may review it."""
        if self.owner == _process_claim():
            self.owner = None

    def list_waiting(self) -> list[PendingTurn]:
        """The turns no running review holds, oldest first."""
        return [turn for turn in self.turns if not _is_claim_live(turn.claim)]

    def append(self, turn: PendingTurn) -> None:
        self.turns.append(turn)

    def claim(self, batches: list[list[PendingTurn]]) -> list[list[PendingTurn]]:
        """Hold every turn of *batches* for this process, an attempt spent on each."""
        claim = _process_claim()
        for batch in batches:
            for turn in batch:
                turn.claim = claim
                turn.attempts += 1
        return batches

    def remove(self, turns: list[PendingTurn]) -> None:
        """Forget *turns*: their review has finished."""
        done = {turn.id for turn in turns}
        self.turns = [turn for turn in self.turns if turn.id not in done]

    def release(self, turns: list[PendingTurn]) -> int:
        """Hand *turns* back to the queue; how many still have a review to spend."""
        held = {turn.id for turn in turns}
        retry = 0
        for turn in self.turns:
            if turn.id in held:
                turn.claim = None
                retry += turn.attempts < MAX_REVIEW_ATTEMPTS
        return retry

    def drop_exhausted(self) -> None:
        """Drop the waiting turns that have no review left, and say so."""
        exhausted = [
            turn for turn in self.list_waiting() if turn.attempts >= MAX_REVIEW_ATTEMPTS
        ]
        if not exhausted:
            return
        self.remove(exhausted)
        logger.warning(
            "Memory review of %d turn(s) did not finish %d times; dropped.",
            len(exhausted),
            MAX_REVIEW_ATTEMPTS,
        )


@contextmanager
def open_queue(key: str, name: str = "") -> Iterator[PendingQueue]:
    """Conversation *key*'s queue, written back when the block ends without error.

    Taken under the store's lock, and held for the whole block: read, change,
    write. A *name* given replaces the recorded one, so the queue carries the
    conversation's latest display name. A file that cannot be read raises
    `OSError` rather than reading as empty, because writing an empty queue back
    over it would lose every turn it held.
    """
    with store.locked():
        queue = _read_queue(key)
        if name:
            queue.name = name
        queue.drop_exhausted()
        yield queue
        queue.drop_exhausted()
        _write_queue(queue)


def list_pending_keys() -> list[str]:
    """The key of every queue in the store, whichever conversation wrote it.

    The store is shared by every project and every process on the machine, so
    a caller that reads these must not take them for its own: a queue's file
    records the key it belongs to and the name it was written under.
    """
    try:
        names = sorted(os.listdir(paths.pending_dir()))
    except OSError:
        return []
    keys: list[str] = []
    for name in names:
        if not name.endswith(".json"):
            continue
        text = store.read_document_strict(os.path.join(paths.pending_dir(), name))
        try:
            payload = json.loads(text) if text is not None else None
        except ValueError:
            continue
        key = payload.get("key") if isinstance(payload, dict) else None
        if isinstance(key, str) and key and paths.pending_path(key).endswith(name):
            keys.append(key)
    return keys


def _read_queue(key: str) -> PendingQueue:
    path = paths.pending_path(key)
    if not os.path.exists(path):
        return PendingQueue(key=key)
    text = store.read_document_strict(path)
    try:
        payload = json.loads(text) if text is not None else None
    except ValueError:
        payload = None
    if not isinstance(payload, dict):
        raise OSError(
            f"{path} could not be read, so its memory review queue was left as it "
            "is. Fix or move that file, and the next turn starts a new queue."
        )
    raw_turns = payload.get("turns")
    turns = [
        turn
        for turn in map(_parse_turn, raw_turns if isinstance(raw_turns, list) else [])
        if turn is not None
    ]
    name = payload.get("name")
    return PendingQueue(
        key=key,
        name=name if isinstance(name, str) else "",
        turns=turns,
        owner=_text_or_none(payload.get("owner")),
        cwd=_text_or_none(payload.get("cwd")) or "",
    )


def _parse_turn(raw: object) -> PendingTurn | None:
    """A turn as the file holds it, or `None` (and a log line) when it is not one."""
    if not isinstance(raw, dict):
        return None
    try:
        messages = ModelMessagesTypeAdapter.validate_python(raw.get("messages"))
    except ValueError:
        logger.warning("A waiting memory review turn could not be read; dropped.")
        return None
    attempts = raw.get("attempts")
    claim = raw.get("claim")
    turn_id = raw.get("id")
    return PendingTurn(
        messages=list(messages),
        started_at=_text_or_none(raw.get("started_at")),
        ended_at=_text_or_none(raw.get("ended_at")),
        attempts=attempts if isinstance(attempts, int) else 0,
        claim=_text_or_none(claim),
        id=turn_id if isinstance(turn_id, str) and turn_id else uuid.uuid4().hex,
    )


def _write_queue(queue: PendingQueue) -> None:
    """Replace the file atomically; an empty queue leaves no file behind."""
    path = paths.pending_path(queue.key)
    if not queue.turns:
        try:
            os.remove(path)
        except FileNotFoundError:
            pass
        return
    payload = {
        "key": queue.key,
        "name": queue.name,
        "owner": queue.owner,
        "cwd": queue.cwd,
        "turns": [_dump_turn(turn) for turn in queue.turns],
    }
    store.write_document(path, json.dumps(payload))


def _dump_turn(turn: PendingTurn) -> dict:
    return {
        "id": turn.id,
        "messages": ModelMessagesTypeAdapter.dump_python(turn.messages, mode="json"),
        "started_at": turn.started_at,
        "ended_at": turn.ended_at,
        "attempts": turn.attempts,
        "claim": turn.claim,
    }


def _text_or_none(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


# Per pid, so a forked child names itself and not its parent.
_process_claims: dict[int, str] = {}


def _process_claim() -> str:
    """This process, as a claim names it: its pid and when it started.

    The start time is what tells this process from a later one that reuses the
    pid, so a claim left by a process that died is never mistaken for a live one.
    """
    pid = os.getpid()
    claim = _process_claims.get(pid)
    if claim is None:
        claim = f"{pid}:{psutil.Process(pid).create_time()}"
        _process_claims[pid] = claim
    return claim


def _is_claim_live(claim: str | None) -> bool:
    """Whether *claim* names a process that is running now."""
    if not claim:
        return False
    if claim == _process_claim():
        return True
    pid, _, started = claim.partition(":")
    try:
        process = psutil.Process(int(pid))
        return (
            abs(process.create_time() - float(started)) < _START_TIME_TOLERANCE_SECONDS
        )
    except (ValueError, psutil.Error):
        return False
