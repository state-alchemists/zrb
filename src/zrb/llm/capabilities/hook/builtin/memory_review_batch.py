"""Batching the memory reviewer: read several completed turns in one run.

A reviewer run pays a fixed price whatever the turn held — its prompt, its tool
rounds, its reasoning — and its normal answer is "nothing". So the turns wait in
a queue until `LLM_MEMORY_REVIEWER_BATCH_TURNS` are pending, and the reviewer
reads them together. Every turn is still reviewed; only the number of runs drops.

A pending turn leaves the queue by one of six doors, and these are all of them:

* the batch fills (`collect_turn`, on `Stop`);
* the date changes between two pending turns, so a day's page never receives a
  turn that belongs to its neighbour (also `collect_turn`);
* the history is compacted (`flush_pending`, on `PostCompact`);
* the chat sits quiet (`flush_pending`, on `Idle`);
* the chat quits (`flush_pending`, on `SessionEnd`), within the quit's budget;
* the next interactive session starts (`replay_pending`), which reads every
  queue a conversation that has ended left, whichever one it was.

A flush door takes only the queue of the conversation whose event fired it
(`get_session_ownership_key()`, the key `collect_turn` files under): the review
runs under that event's session and memory context, and another conversation's
turns reviewed there would be misattributed. A queue whose conversation never
gets its own event waits on disk for one: correct attribution beats promptness.
Neither chat leaves one behind on purpose. The terminal has one conversation, filed
under one key, and fires `SessionEnd` for it at exit. The web chat fires `Idle` and
`SessionEnd` for each conversation under its own id
(`runner/chat/chat_session_quiet.py`),
whether the conversation has its own manager or shares the one its chat task
was built with, and the server's shutdown fires `SessionEnd` for every open one.

A turn that a door took is not gone until its review has run. The queue is on
disk (`memory_review_queue.py`), and a turn leaves the file only when a review
that read it has finished; one that is cancelled at its timeout, or that fails,
leaves its turns where they were, at the front, so the next door reviews them
first. Each turn is given `MAX_REVIEW_ATTEMPTS` runs, because a turn whose review
never ends would otherwise be paid for on every door for good; the one that runs
out is dropped and said so in the log. The queue is not the only guard: an agent
hook wraps up before its timeout (`hook_budget.HookBudget`), so a timeout is the
exception a hung request causes, not the usual end of a long review.

A process that is killed leaves its queue on disk, and the next process filed
under the same conversation reviews it at its first door, with the attempt the
killed review spent already counted. With a batch of one the reviewer reads
each turn directly, as it always did; only the flush hook is installed, so a
queue a run with a larger batch left is still drained, not stranded.

The reviewer a `ReviewBatch` calls belongs to the hook manager that registered
it, so a sub-agent's hooks (which the matchers already exclude) cannot reach it.
The queue it reads belongs to the conversation, not to the manager: a second
manager filed under the same key reads the same file, which is what lets a
restarted process pick up where the killed one stopped.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
from typing import TYPE_CHECKING

from zrb.config.config import CFG
from zrb.llm.capabilities.hook.builtin.memory_review_claims import (
    ClaimedBatch,
    claim_next_batch,
    claim_off_loop,
    claim_waiting_batches,
    enqueue_turn,
    flatten,
    list_replayable_queues,
    release_batches,
    release_claimed_batch,
    settle_after_interrupt,
    settle_turns,
)
from zrb.llm.capabilities.hook.builtin.memory_review_queue import PendingTurn
from zrb.llm.capabilities.hook.builtin.memory_review_turn import distill_turn
from zrb.llm.capabilities.hook.contracts.interface import HookResult
from zrb.llm.capabilities.hook.contracts.schema import (
    AgentHookConfig,
    HookConfig,
    MatcherConfig,
)
from zrb.llm.capabilities.hook.contracts.types import (
    HookEvent,
    HookType,
    MatcherOperator,
)
from zrb.llm.capabilities.hook.execution.hook_deadline import (
    hook_deadline,
    hook_deadline_share,
)
from zrb.llm.contracts.memory import paths, store
from zrb.llm.contracts.shared.ambient_state import (
    get_current_context_session,
    get_effective_cwd,
    get_session_ownership_key,
    in_working_dir,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from zrb.llm.capabilities.hook.contracts.interface import HookCallable, HookContext

logger = logging.getLogger(__name__)

FLUSH_NAME = "memory-review-flush"


class ReviewBatch:
    """The reviewer, and when it reads the turns its conversation's queue holds."""

    def __init__(self, review: "HookCallable") -> None:
        # The reviewer as registered: its matchers still guard the call, which is
        # why a batch's payload carries `memory_due` and `nested_run` too.
        self._review = review

    async def collect_turn(self, context: "HookContext") -> HookResult:
        """`Stop`: file the turn's receipt section, and review once the batch is full."""
        data = _event_data_of(context)
        turn_messages = data.get("turn")
        messages = turn_messages or data.get("history")
        if data.get("nested_run") or not messages:
            # Not a turn this batch can describe (a lane's Stop, or a payload with
            # no transcript): the reviewer reads the event as it always did.
            with in_working_dir(context.cwd):
                return await self._review(context)
        turn = distill_turn(
            list(messages),
            _text_or_none(data.get("turn_started_at")),
            _text_or_none(data.get("turn_ended_at")),
            from_history=not turn_messages and bool(data.get("history")),
        )
        return await self._file_turn(context, turn)

    async def flush_pending(self, context: "HookContext") -> HookResult:
        """`PostCompact`, `Idle`, `SessionEnd`: review what is waiting, now."""
        if context.event is HookEvent.POST_COMPACT and not _event_data_of(context).get(
            "compacted"
        ):
            # `PostCompact` fires on every turn; only one that replaced history
            # is a compaction.
            return HookResult()
        # Only the queue of the conversation this event belongs to: the review
        # runs under this event's ambient session and memory context, so another
        # conversation's turns would be read, and their claims filed, under the
        # wrong one.
        key = paths.receipt_stem(get_session_ownership_key())
        has_ended = context.event is HookEvent.SESSION_END
        try:
            recorded_cwd, batches = await claim_off_loop(
                lambda: claim_waiting_batches(key, has_ended),
                lambda claimed: release_batches(key, claimed[1]),
            )
        except OSError as error:
            logger.warning("Memory review queue unavailable (%s).", error)
            return HookResult()
        review_context = (
            dataclasses.replace(context, cwd=recorded_cwd) if recorded_cwd else context
        )
        return await self._review_batches(review_context, key, batches)

    async def replay_pending(
        self,
        context: "HookContext",
        seconds: float,
        on_start: "Callable[[int], None] | None" = None,
    ) -> int:
        """Review every queue a conversation left behind; how many turns were read.

        Run once at the start of an interactive session, before its first
        memory block: a quit no longer waits for its review, so the turns it
        left are this session's to read, whichever conversation queued them.
        A queue whose conversation is still running in another process is left
        to that process. Each queue is reviewed under the name and in the
        directory it was recorded with, given to the reviewer in its note, never
        by borrowing that session's state.

        One batch is claimed at a time, just before its review: a replay that is
        cut or killed has spent an attempt only on the batch it was reviewing,
        and the queues behind it are untouched, so starting and leaving the chat
        twice never drops a turn that was not reviewed. A batch whose review
        fails stays queued and the replay moves to the next queue. The replay
        stops at *seconds*; what it did not reach stays queued, for the next
        session. *on_start* is told how many turns wait, before the first
        review, so a person waiting on the prompt can be told why: the most
        this replay will read, since another session may take a queue first.
        """
        try:
            queues = await asyncio.to_thread(list_replayable_queues)
        except OSError as error:
            logger.warning("Memory review queue unavailable (%s).", error)
            return 0
        waiting = sum(count for _key, count in queues)
        if waiting and on_start is not None:
            on_start(waiting)
        reviewed = 0
        try:
            with hook_deadline(seconds):
                async with asyncio.timeout(seconds):
                    for key, _count in queues:
                        reviewed += await self._replay_queue(context, key)
        except TimeoutError:
            logger.warning(
                "Memory review replay stopped after %ss; the rest waits for the "
                "next session.",
                seconds,
            )
        return reviewed

    async def _file_turn(self, context: "HookContext", turn: PendingTurn) -> HookResult:
        stem = paths.receipt_stem(get_session_ownership_key())
        name = get_current_context_session()
        cwd = get_effective_cwd(context.cwd)
        try:
            batches = await claim_off_loop(
                lambda: enqueue_turn(stem, name, cwd, turn),
                lambda claimed: release_batches(stem, claimed),
            )
        except (OSError, ValueError, TypeError) as error:
            # A receipt that cannot be written must not cost the turn: it is
            # reviewed now, alone, as a batch of one would be.
            logger.warning("Memory review queue unavailable (%s).", error)
            with in_working_dir(cwd):
                return await self._review(_create_batch_context(context, [turn], stem))
        return await self._review_batches(context, stem, batches)

    async def _replay_queue(self, context: "HookContext", key: str) -> int:
        """Review *key*'s queue a batch at a time; how many turns were reviewed."""
        reviewed = 0
        while True:
            try:
                claimed = await claim_off_loop(
                    lambda: claim_next_batch(key), release_claimed_batch
                )
            except OSError as error:
                logger.warning("Memory review queue unavailable (%s).", error)
                return reviewed
            if claimed is None:
                return reviewed
            result = await self._review_claimed_batch(context, claimed)
            if not result.success:
                # Released and waiting again: claiming it at once would spend
                # its last attempt in this same replay.
                return reviewed
            reviewed += len(claimed.batch)

    async def _review_claimed_batch(
        self, context: "HookContext", claimed: ClaimedBatch
    ) -> HookResult:
        return await self._review_batches(
            dataclasses.replace(context, cwd=claimed.cwd or context.cwd),
            claimed.key,
            [claimed.batch],
            claimed.name,
        )

    async def _review_batches(
        self,
        context: "HookContext",
        key: str,
        batches: list[list[PendingTurn]],
        conversation_name: str = "",
    ) -> HookResult:
        """Review *batches* in order; whatever is not reviewed stays queued.

        A batch is unreviewed when its review failed, or when the hook was
        cancelled (its timeout, or the exit) while it ran or before it began.
        A reviewed batch leaves the queue as soon as its review returns, so a
        later cancel cannot hand it to a second review. Each review reads its
        batch's day as today (`store.as_of`), so whatever it dates is dated by
        the turns, not by when the review ran.
        """
        remaining_batches = list(batches)
        in_flight: list[PendingTurn] | None = None
        result = HookResult()
        try:
            while remaining_batches:
                in_flight = remaining_batches[0]
                result = await self._review_one_batch(
                    context, key, in_flight, len(remaining_batches), conversation_name
                )
                current_batch, in_flight = in_flight, None
                if not result.success:
                    await asyncio.to_thread(
                        settle_turns,
                        key,
                        reviewed=[],
                        failed_turns=current_batch,
                        unstarted_turns=flatten(remaining_batches[1:]),
                    )
                    return result
                await asyncio.to_thread(
                    settle_turns, key, reviewed=current_batch, failed_turns=[]
                )
                remaining_batches.pop(0)
        except BaseException:
            # On the loop, not in a thread: a cancelled task gets no second await
            # it can count on, and the release is one small file.
            settle_after_interrupt(key, remaining_batches, in_flight, result.success)
            raise
        return result

    async def _review_one_batch(
        self,
        context: "HookContext",
        key: str,
        batch: list[PendingTurn],
        batches_left: int,
        conversation_name: str,
    ) -> HookResult:
        # One call may review two batches; the second must not read a budget the
        # first has spent.
        with (
            hook_deadline_share(batches_left),
            store.as_of(batch[-1].day),
            in_working_dir(context.cwd),
        ):
            return await self._review(
                _create_batch_context(context, batch, key, conversation_name)
            )


def create_review_flush_hook_config() -> HookConfig:
    """The hook that reviews what waits, when a turn is not what ends the wait.

    It builds no agent: the `AgentHookConfig` is the shape registration needs,
    and the callable swapped in is `ReviewBatch.flush_pending`. Its timeout is
    the reviewer's, because the end of a one-shot run waits an agent hook's own
    timeout and this is the hook that holds the reviewer's run at that moment.
    The interactive quit caps that wait, and the turns it cuts stay queued.
    """
    return HookConfig(
        name=FLUSH_NAME,
        events=[HookEvent.POST_COMPACT, HookEvent.IDLE, HookEvent.SESSION_END],
        type=HookType.AGENT,
        config=AgentHookConfig(system_prompt="", tools=[]),
        matchers=[
            # A sub-agent's compaction is not the conversation's.
            MatcherConfig(
                field="event_data.nested_run",
                operator=MatcherOperator.EQUALS,
                value=False,
            )
        ],
        is_async=True,
        timeout=batch_timeout(CFG.LLM_HOOK_MEMORY_REVIEWER_TIMEOUT),
    )


def batch_timeout(base: int) -> int:
    """The reviewer's timeout for a batch: *base* for one turn, half again per extra.

    A run over three turns makes more tool rounds than a run over one, and a
    run that is cancelled keeps only what it had already written for any of them.
    """
    return base * (CFG.LLM_MEMORY_REVIEWER_BATCH_TURNS + 1) // 2


def _create_batch_context(
    context: "HookContext",
    turns: list[PendingTurn],
    key: str,
    conversation_name: str = "",
) -> "HookContext":
    """The `Stop` the reviewer is handed for *turns*, as if they were one event.

    The reviewer reads receipts, not transcripts. Each batch carries
    `receipts` — the page those turns are filed on, frontmatter and one section
    per turn — so what it reads is what the store keeps, and no tool call's
    arguments or returns are anywhere in it. The span is the first turn's start
    to the last turn's end.
    """
    event_data: dict[str, object] = {
        "receipts": ["\n\n".join(turn.section.to_content() for turn in turns)],
        "turn_started_at": turns[0].started_at,
        "turn_ended_at": turns[-1].ended_at,
        "memory_due": True,
        "nested_run": False,
    }
    if conversation_name:
        # A replay's turns belong to an earlier conversation; the note names it.
        event_data["conversation_name"] = conversation_name
    return dataclasses.replace(
        context,
        event=HookEvent.STOP,
        event_data=event_data,
        last_assistant_message=None,
    )


def _event_data_of(context: "HookContext") -> dict:
    return context.event_data if isinstance(context.event_data, dict) else {}


def _text_or_none(value: object) -> str | None:
    return value if isinstance(value, str) and value else None
