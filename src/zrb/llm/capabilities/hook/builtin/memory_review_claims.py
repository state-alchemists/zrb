"""Claiming and settling batches of pending turns on a conversation's queue.

Every function here is plain blocking file work on `memory_review_queue`; the
hook (`memory_review_batch.ReviewBatch`) decides when to call them. A claim marks
turns as held by one review and spends an attempt; settling hands each turn back
reviewed, failed (keeping its attempt) or unstarted (attempt refunded).
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, TypeVar

from zrb.config.config import CFG
from zrb.llm.capabilities.hook.builtin.memory_review_queue import (
    PendingTurn,
    list_pending_keys,
    open_receipt,
)

if TYPE_CHECKING:
    from collections.abc import Callable

logger = logging.getLogger(__name__)

_Claimed = TypeVar("_Claimed")


@dataclass(frozen=True)
class ClaimedBatch:
    """The batch a replay holds, with where its conversation ran and its name."""

    key: str
    name: str
    cwd: str
    batch: list[PendingTurn]


def enqueue_turn(
    key: str, name: str, cwd: str, turn: PendingTurn
) -> list[list[PendingTurn]]:
    """Append *turn* to *key*'s queue; the batches it completes, claimed."""
    size = CFG.LLM_MEMORY_REVIEWER_BATCH_TURNS
    with open_receipt(key, name) as queue:
        queue.take_ownership()
        # A replay in another project reads the turns' relative paths against this.
        queue.cwd = cwd
        waiting = queue.list_waiting()
        batches: list[list[PendingTurn]] = []
        if waiting and waiting[-1].day != turn.day:
            batches.extend(split_by_day(waiting, size))
            waiting = []
        queue.append(turn)
        waiting.append(turn)
        if len(waiting) >= size:
            # Turns handed back by a review that did not finish wait in front of
            # the new one, so the whole queue is split, not taken as one batch.
            batches.extend(split_by_day(waiting, size))
        return queue.claim(batches)


def claim_waiting_batches(
    key: str, has_ended: bool = False
) -> tuple[str, list[list[PendingTurn]]]:
    """The queue's recorded cwd and every unclaimed waiting batch of *key*.

    When the conversation *has_ended*, its queue stops being this process's: a
    review this flush does not finish is the next session's to replay, even
    while this process (a web server) keeps running.
    """
    with open_receipt(key) as queue:
        if has_ended:
            queue.release_ownership()
        batches = split_by_day(
            queue.list_waiting(), CFG.LLM_MEMORY_REVIEWER_BATCH_TURNS
        )
        return queue.cwd, queue.claim(batches)


def list_replayable_queues() -> list[tuple[str, int]]:
    """``(key, waiting turns)`` of every queue no running conversation owns.

    Oldest first, by the first waiting turn's end. Nothing is claimed here:
    each batch is claimed just before its review (`claim_next_batch`).
    """
    found: list[tuple[str, str, int]] = []
    for key in list_pending_keys():
        try:
            with open_receipt(key) as queue:
                waiting = [] if queue.is_owned_elsewhere else queue.list_waiting()
        except OSError as error:
            # One queue that cannot be read must not cost the others theirs.
            logger.warning("Memory review queue unavailable (%s).", error)
            continue
        if waiting:
            found.append((waiting[0].ended_at or "", key, len(waiting)))
    return [(key, count) for _ended, key, count in sorted(found)]


def claim_next_batch(key: str) -> ClaimedBatch | None:
    """Claim the oldest waiting batch of *key*'s queue, or `None` when none waits."""
    with open_receipt(key) as queue:
        if queue.is_owned_elsewhere:
            return None
        batches = split_by_day(
            queue.list_waiting(), CFG.LLM_MEMORY_REVIEWER_BATCH_TURNS
        )
        if not batches:
            return None
        (batch,) = queue.claim(batches[:1])
        return ClaimedBatch(key, queue.name, queue.cwd, batch)


def release_claimed_batch(claimed: ClaimedBatch | None) -> None:
    if claimed is not None:
        release_batches(claimed.key, [claimed.batch])


def release_batches(key: str, batches: list[list[PendingTurn]]) -> None:
    """Unclaim *batches* that no review read, refunding their attempt."""
    settle_turns(key, reviewed=[], failed_turns=[], unstarted_turns=flatten(batches))


def settle_after_interrupt(
    key: str,
    remaining_batches: list[list[PendingTurn]],
    in_flight: list[PendingTurn] | None,
    last_succeeded: bool,
) -> None:
    """Settle remaining batches on cancel without blaming unstarted batches."""
    if not remaining_batches:
        return
    current = remaining_batches[0]
    if in_flight is not None:
        reviewed, failed = [], in_flight
    elif last_succeeded:
        reviewed, failed = current, []
    else:
        reviewed, failed = [], current
    settle_turns(
        key,
        reviewed=reviewed,
        failed_turns=failed,
        unstarted_turns=flatten(remaining_batches[1:]),
    )


def settle_turns(
    key: str,
    reviewed: list[PendingTurn],
    failed_turns: list[PendingTurn],
    unstarted_turns: list[PendingTurn] | None = None,
) -> None:
    """Forget *reviewed*, hand *failed_turns* back, and unclaim *unstarted_turns*.

    *failed_turns* belong to the batch that was passed to the reviewer and
    failed or was cancelled, so they keep their attempt count.
    *unstarted_turns* belong only to later batches that were claimed together
    with an earlier batch and never passed to the reviewer at all, so releasing
    them clears their claim and refunds the unspent attempt.
    """
    unstarted = unstarted_turns or []
    if not reviewed and not failed_turns and not unstarted:
        return
    try:
        with open_receipt(key) as queue:
            queue.remove(reviewed)
            retry = queue.release(failed_turns)
            if unstarted:
                queue.release_unstarted(unstarted)
    except OSError as error:
        logger.warning("Memory review queue unavailable (%s).", error)
        return
    if retry:
        logger.warning(
            "Memory review of %d turn(s) did not finish; they wait for the "
            "next review.",
            retry,
        )


async def claim_off_loop(
    claim: "Callable[[], _Claimed]", release: "Callable[[_Claimed], None]"
) -> "_Claimed":
    """Run *claim* in a thread: a lock wait must not stall the chat's loop.

    A thread cannot be cancelled, so a cancel that lands while it runs would
    leave its claims held by a review that never starts. *release* hands them
    back when the thread returns instead.
    """
    job = asyncio.ensure_future(asyncio.to_thread(claim))
    try:
        return await asyncio.shield(job)
    except asyncio.CancelledError:
        job.add_done_callback(lambda done: _release_abandoned(done, release))
        raise


def split_by_day(turns: list[PendingTurn], size: int) -> list[list[PendingTurn]]:
    """*turns* in batches of at most *size*, none crossing from one day to the next."""
    batches: list[list[PendingTurn]] = []
    for turn in turns:
        if batches and len(batches[-1]) < size and batches[-1][-1].day == turn.day:
            batches[-1].append(turn)
        else:
            batches.append([turn])
    return batches


def flatten(batches: list[list[PendingTurn]]) -> list[PendingTurn]:
    return [turn for batch in batches for turn in batch]


def _release_abandoned(
    job: "asyncio.Future[_Claimed]", release: "Callable[[_Claimed], None]"
) -> None:
    if job.cancelled() or job.exception() is not None:
        return
    release(job.result())
