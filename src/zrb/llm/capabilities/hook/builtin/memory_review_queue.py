"""The turns waiting for a memory review, written as a session receipt.

One page per conversation, `journal/sessions/<hash16>.md` (`paths.receipt_path`).
It is a Markdown page rather than a machine-only JSON file: the store
is where what happened is said, and a receipt says it in the same shape as every
other page — frontmatter, then one section per turn (`receipt.py`). It is
gitignored all the same, because retention deletes it. A receipt
holds no tool arguments and no tool results; what a turn was is distilled before
it reaches the store.

Every change is one transaction under the store's lock: take the lock, read the
page, change it, write it back (`open_queue`). `collect_turn` appending while a
review settles, or another process reading the same receipt, is the normal case.

A turn waits in the page until a review that read it has finished. A review
*claims* its turns first: the claim names the process (`_process_claim`) and
spends one of the turn's `MAX_REVIEW_ATTEMPTS`, both written before the review
starts. Another review skips a turn whose claim names a process that is still
running, so no turn is read twice at once; a claim whose process has died is
nobody's, so a killed review leaves its turns to the next one with the attempt
already counted. That count is what stops a turn whose review never finishes
from being paid for on every start for good.

A reviewed turn leaves the waiting set but stays on the page, marked with its own
`status`, and a page with nothing waiting is written back as `status:
consolidated`: the receipt is then a record of the session, deleted only by
`retention.prune_receipts` once it is old enough. `pending` is the state a receipt is
never pruned in. The state is per section and not per page because a review takes
a batch: one turn's claim, or one turn's spent attempt, is not its neighbour's.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field

import psutil

from zrb.llm.contracts.memory import paths, store
from zrb.llm.contracts.memory.receipt import (
    STATUS_CONSOLIDATED,
    STATUS_DROPPED,
    STATUS_PENDING,
    STATUS_REVIEWED,
    SessionReceipt,
    TurnSection,
    clock,
    first_line,
)

logger = logging.getLogger(__name__)

# How many reviews a turn is given before it is dropped: the first, and one more
# after a timeout, a failure or a killed process. A third would pay the same
# receipt again for a review that has twice not finished.
MAX_REVIEW_ATTEMPTS = 2

# How far a running process's start time may drift from the one its claim
# recorded and still be the same process. A reused pid starts later than that.
_START_TIME_TOLERANCE_SECONDS = 1.0


@dataclass
class PendingTurn:
    """One completed turn waiting for its review: its section, and when it ran.

    The section is the page's own object. Its status, claim and attempt count are
    written from here, so what the turn says and where its review stands cannot
    drift apart — which is what a page-level claim and attempt count did, and why
    a turn queued after a claim looked claimed by it and was never read again.

    ``text`` is the section without that state: what the reviewer reads, and what
    names the turn. ``started_at`` and ``ended_at`` are rebuilt from the section's
    own day and its clocks, which is all the page keeps.
    """

    section: TurnSection
    started_at: str | None = None
    ended_at: str | None = None
    # Reviews of this turn that were started and have not finished.
    attempts: int = 0
    # The process whose review holds the turn now, or `None` when it waits.
    claim: str | None = None
    id: str = ""

    def __post_init__(self) -> None:
        # Every turn carries a unique persistent id so two identical short turns
        # within the same minute are never collapsed and settled together.
        if not self.id:
            self.id = self.section.id or uuid.uuid4().hex[:16]
        self.section.id = self.id

    @property
    def text(self) -> str:
        """The turn as a review reads it: its span and its three lines."""
        return self.section.to_content()

    @property
    def day(self) -> str:
        """The day the turn ended on, as the note files it (`YYYY-MM-DD`)."""
        return self.section.date or (self.ended_at or "")[:10]


@dataclass
class PendingQueue:
    """One conversation's waiting turns, oldest first, as `open_queue` read them.

    ``key`` is the receipt's stem — the hashed conversation key. ``record`` holds
    every section the page carries, waiting or already reviewed, because a
    consolidated receipt is the session's record and a review must not erase it.
    """

    key: str
    # The conversation's display name, for a review that runs outside it.
    name: str = ""
    turns: list[PendingTurn] = field(default_factory=list)
    # The process that last queued a turn here, while the conversation runs in
    # it: cleared on its `SessionEnd`, so a process that outlives the
    # conversation (a web server) does not keep its receipt from a replay.
    owner: str | None = None
    # The directory the conversation ran in, for a review that runs elsewhere.
    cwd: str = ""
    # The day the page belongs to: the day its last turn ended on.
    date: str = ""
    # Every section on the page, in the order it was written.
    record: list[TurnSection] = field(default_factory=list)

    @property
    def status(self) -> str:
        """`pending` while a turn waits, `consolidated` once a review has read them all."""
        return STATUS_PENDING if self.turns else STATUS_CONSOLIDATED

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
        self.record.append(turn.section)
        self.date = turn.day or self.date

    def claim(self, batches: list[list[PendingTurn]]) -> list[list[PendingTurn]]:
        """Hold every turn of *batches* for this process, an attempt spent on each."""
        claim = _process_claim()
        for batch in batches:
            for turn in batch:
                turn.claim = claim
                turn.attempts += 1
        return batches

    def remove(self, turns: list[PendingTurn], status: str = STATUS_REVIEWED) -> None:
        """Settle *turns* as *status*: their review is over. The page keeps them."""
        done = {turn.id for turn in turns}
        for turn in self.turns:
            if turn.id in done:
                turn.section.status = status
                turn.section.claim = ""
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

    def release_unstarted(self, turns: list[PendingTurn]) -> None:
        """Release *turns* claimed by this process that were never reviewed,
        refunding their attempt idempotently."""
        held = {turn.id for turn in turns}
        mine = _process_claim()
        for turn in self.turns:
            if turn.id in held and turn.claim == mine:
                turn.claim = None
                turn.attempts = max(0, turn.attempts - 1)

    def drop_exhausted(self) -> None:
        """Drop the waiting turns that have no review left, and say so."""
        exhausted = [
            turn for turn in self.list_waiting() if turn.attempts >= MAX_REVIEW_ATTEMPTS
        ]
        if not exhausted:
            return
        self.remove(exhausted, STATUS_DROPPED)
        logger.warning(
            "Memory review of %d turn(s) did not finish %d times; dropped.",
            len(exhausted),
            MAX_REVIEW_ATTEMPTS,
        )


@contextmanager
def open_queue(key: str, name: str = "") -> Iterator[PendingQueue]:
    """Conversation *key*'s receipt, written back when the block ends without error.

    *key* is the conversation's raw key; it is hashed here and nowhere else, so
    the page never learns it. Taken under the store's lock, and held for the
    whole block: read, change, write. A *name* given replaces the recorded one,
    so the receipt carries the conversation's latest display name.
    """
    with open_receipt(paths.receipt_stem(key), name) as queue:
        yield queue


@contextmanager
def open_receipt(stem: str, name: str = "") -> Iterator[PendingQueue]:
    """The receipt filed as *stem*, written back when the block ends without error.

    The replay opens receipts this way: a page that outlived its conversation
    has no name a caller could hash, only the one on its file. A page that
    cannot be read raises `OSError` rather than reading as empty, because
    writing an empty receipt back over it would lose every turn it held.
    """
    with store.locked():
        queue = _read_receipt(stem)
        if name:
            queue.name = name
        queue.drop_exhausted()
        yield queue
        queue.drop_exhausted()
        _write_receipt(queue)


def list_pending_keys() -> list[str]:
    """The receipt stem — the hashed key — of every receipt with turns waiting.

    Migrates any legacy `.state/pending/<stem>.json` queues left by an earlier
    version into Markdown session receipts before listing so pending reviews are
    never lost across an upgrade.
    """
    _migrate_legacy_pending_queues()
    try:
        names = sorted(os.listdir(paths.sessions_dir()))
    except OSError:
        return []
    stems: list[str] = []
    for name in names:
        if not name.endswith(".md"):
            continue
        text = store.read_document_strict(os.path.join(paths.sessions_dir(), name))
        receipt = SessionReceipt.from_markdown(text) if text is not None else None
        if receipt is not None and receipt.is_pending:
            stems.append(name.removesuffix(".md"))
    return stems


def _read_receipt(stem: str) -> PendingQueue:
    path = _receipt_file(stem)
    _convert_legacy_pending_file(stem)
    if not os.path.exists(path):
        return PendingQueue(key=stem)
    text = store.read_document_strict(path)
    receipt = SessionReceipt.from_markdown(text) if text is not None else None
    if receipt is None:
        raise OSError(
            f"{path} could not be read, so its memory review queue was left as it "
            "is. Fix or move that file, and the next turn starts a new queue."
        )
    return PendingQueue(
        key=stem,
        name=receipt.name,
        turns=[
            _turn_from_section(section, idx)
            for idx, section in enumerate(receipt.turns)
            if section.status == STATUS_PENDING
        ],
        owner=receipt.owner or None,
        cwd=receipt.cwd,
        date=receipt.date,
        record=list(receipt.turns),
    )


def turn_id(text: str) -> str:
    """A section's name, derived from what it says.

    A review reads the page, and settles it by opening the page again, so a turn
    that cannot be named twice could never be removed or handed back. Two
    identical sections in one conversation are one turn, which is what a receipt
    says they were.
    """
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _turn_from_section(section: TurnSection, position: int = 0) -> PendingTurn:
    """One waiting turn as the page holds it: the clocks are rebuilt on its own day.

    The section keeps its own id, day and minute of day, so a turn reads back as
    the instant it ran and stays distinct from an identical neighbour turn.
    """
    persisted_id = section.id or f"{position}:{turn_id(section.to_content())}"
    return PendingTurn(
        section=section,
        started_at=_instant(section.date, section.start),
        ended_at=_instant(section.date, section.end),
        attempts=section.attempts,
        claim=section.claim or None,
        id=persisted_id,
    )


def _instant(day: str, clock: str) -> str | None:
    if not day or not clock:
        return None
    return f"{day}T{clock}:00"


def _write_receipt(queue: PendingQueue) -> None:
    """Replace the page atomically; a page holding no turn of any kind leaves none."""
    path = _receipt_file(queue.key)
    if not queue.record:
        try:
            os.remove(path)
        except FileNotFoundError:
            pass
        return
    for turn in queue.turns:
        # Written from the turn, so the page never says a claim or an attempt the
        # queue does not hold.
        turn.section.claim = turn.claim or ""
        turn.section.attempts = turn.attempts
    receipt = SessionReceipt(
        id=queue.key,
        session=queue.key,
        date=queue.date,
        status=queue.status,
        waiting=len(queue.turns),
        owner=queue.owner or "",
        name=queue.name,
        cwd=queue.cwd,
        turns=list(queue.record),
    )
    store.write_document(path, receipt.to_markdown())


def _receipt_file(stem: str) -> str:
    return os.path.join(paths.sessions_dir(), f"{stem}.md")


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


def _legacy_pending_dir() -> str:
    return os.path.join(paths.memory_dir(), paths.STATE_DIR, "pending")


def _migrate_legacy_pending_queues() -> None:
    """Convert any pre-upgrade `.state/pending/*.json` files into Markdown receipts."""
    directory = _legacy_pending_dir()
    try:
        names = sorted(name for name in os.listdir(directory) if name.endswith(".json"))
    except OSError:
        return
    if not names:
        return
    try:
        with store.locked():
            for name in names:
                _convert_legacy_pending_file(name.removesuffix(".json"))
    except OSError:
        return


def _convert_legacy_pending_file(stem: str) -> None:
    """Convert or merge `.state/pending/<stem>.json` into `journal/sessions/<stem>.md`."""
    legacy_path = os.path.join(_legacy_pending_dir(), f"{stem}.json")
    if not os.path.isfile(legacy_path):
        return
    payload = _read_legacy_json(legacy_path)
    if payload is None:
        return
    sections = _legacy_turns_to_sections(payload.get("turns"))
    if not sections:
        _remove_silent(legacy_path)
        return
    receipt_path = _receipt_file(stem)
    receipt = _merge_or_create_legacy_receipt(stem, receipt_path, payload, sections)
    if receipt is None:
        return
    store.write_document(receipt_path, receipt.to_markdown())
    _remove_silent(legacy_path)


def _merge_or_create_legacy_receipt(
    stem: str,
    receipt_path: str,
    payload: dict[str, object],
    sections: list[TurnSection],
) -> SessionReceipt | None:
    if os.path.exists(receipt_path):
        return _merge_legacy_into_existing(receipt_path, payload, sections)
    return SessionReceipt(
        id=stem,
        session=stem,
        date=sections[-1].date or "",
        status=STATUS_PENDING,
        waiting=len(sections),
        owner=_str_or_empty(payload.get("owner")),
        name=_str_or_empty(payload.get("name")),
        cwd=_str_or_empty(payload.get("cwd")),
        turns=sections,
    )


def _merge_legacy_into_existing(
    receipt_path: str,
    payload: dict[str, object],
    sections: list[TurnSection],
) -> SessionReceipt | None:
    text = store.read_document_strict(receipt_path)
    existing = SessionReceipt.from_markdown(text) if text is not None else None
    if existing is None:
        return None
    merged_turns = _merge_turn_sections(sections, existing.turns)
    waiting = sum(1 for section in merged_turns if section.status == STATUS_PENDING)
    return SessionReceipt(
        id=existing.id,
        session=existing.session,
        date=existing.date or sections[-1].date,
        status=STATUS_PENDING if waiting else STATUS_CONSOLIDATED,
        waiting=waiting,
        owner=existing.owner or _str_or_empty(payload.get("owner")),
        name=existing.name or _str_or_empty(payload.get("name")),
        cwd=existing.cwd or _str_or_empty(payload.get("cwd")),
        turns=merged_turns,
    )


def _merge_turn_sections(
    legacy_sections: list[TurnSection], existing_turns: list[TurnSection]
) -> list[TurnSection]:
    existing_ids = {section.id for section in existing_turns if section.id}
    fresh = [
        section
        for section in legacy_sections
        if not section.id or section.id not in existing_ids
    ]
    return [*fresh, *existing_turns]


def _read_legacy_json(path: str) -> dict[str, object] | None:
    text = store.read_document_strict(path)
    if text is None:
        return None
    try:
        data = json.loads(text)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _legacy_turns_to_sections(raw_turns: object) -> list[TurnSection]:
    if not isinstance(raw_turns, list):
        return []
    sections: list[TurnSection] = []
    for item in raw_turns:
        section = _legacy_turn_to_section(item)
        if section is not None:
            sections.append(section)
    return sections


def _legacy_turn_to_section(raw: object) -> TurnSection | None:
    if not isinstance(raw, dict):
        return None
    started_at = _str_or_empty(raw.get("started_at"))
    ended_at = _str_or_empty(raw.get("ended_at"))
    user, agent, tools = _extract_legacy_messages(raw.get("messages"))
    attempts_raw = raw.get("attempts", 0)
    attempts = (
        attempts_raw
        if isinstance(attempts_raw, int) and not isinstance(attempts_raw, bool)
        else 0
    )
    return TurnSection(
        date=(ended_at or started_at)[:10],
        start=clock(started_at or None),
        end=clock(ended_at or None),
        id=_str_or_empty(raw.get("id")) or uuid.uuid4().hex[:16],
        status=STATUS_PENDING,
        claim=_str_or_empty(raw.get("claim")),
        attempts=max(0, attempts),
        user=first_line(user),
        agent=first_line(agent),
        tools=tools,
    )


def _extract_legacy_messages(messages: object) -> tuple[str, str, str]:
    if not isinstance(messages, list):
        return "", "", ""
    state: list[str] = ["", ""]  # [user, agent]
    tool_names: list[str] = []
    for message in messages:
        parts = message.get("parts") if isinstance(message, dict) else None
        if isinstance(parts, list):
            for part in parts:
                _take_legacy_part(part, state, tool_names)
    return state[0], state[1], ", ".join(tool_names)


def _take_legacy_part(part: object, state: list[str], tool_names: list[str]) -> None:
    if not isinstance(part, dict):
        return
    kind = part.get("part_kind")
    content = part.get("content")
    if kind == "user-prompt" and isinstance(content, str) and content.strip():
        state[0] = content
    elif kind == "text" and isinstance(content, str) and content.strip():
        state[1] = content
    elif kind == "tool-call":
        name = part.get("tool_name")
        if isinstance(name, str) and name and name not in tool_names:
            tool_names.append(name)


def _str_or_empty(value: object) -> str:
    return value if isinstance(value, str) else ""


def _remove_silent(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass
