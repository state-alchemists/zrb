"""Batching the memory reviewer: read several completed turns in one run.

A reviewer run pays a fixed price whatever the turn held — its prompt, its tool
rounds, its reasoning — and its normal answer is "nothing". So the turns wait in
memory until `LLM_MEMORY_REVIEWER_BATCH_TURNS` are pending, and the reviewer
reads them together. Every turn is still reviewed; only the number of runs drops.

A pending turn leaves memory by one of five doors, and these are all of them:

* the batch fills (`collect_turn`, on `Stop`);
* the date changes between two pending turns, so a day's page never receives a
  turn that belongs to its neighbour (also `collect_turn`);
* the history is compacted (`flush_pending`, on `PostCompact`);
* the chat sits quiet (`flush_pending`, on `Idle`);
* the chat quits (`flush_pending`, on `SessionEnd`).

A flush door takes only the queue of the conversation whose event fired it
(`get_session_ownership_key()`, the key `collect_turn` files under): the review
runs under that event's session and memory context, and another conversation's
turns reviewed there would be misattributed. A queue whose conversation never
gets its own event is dropped: correct attribution beats completeness. Neither
chat leaves one behind. The terminal has one conversation, filed under one key,
and fires `SessionEnd` for it at exit. The web chat fires `Idle` and `SessionEnd`
for each conversation under its own id (`runner/chat/chat_session_quiet.py`),
whether the conversation has its own manager or shares the one its chat task
was built with, and the server's shutdown fires `SessionEnd` for every open one.

A turn that a door took is not gone until its review has run. A review that is
cancelled at its timeout, or that fails, hands its turns back to the front of
their queue (`_requeue`), so the next door reviews them first. Each turn is given
`_MAX_REVIEW_ATTEMPTS` runs, because a turn whose review never ends would
otherwise be paid for on every door for good; the one that runs out is dropped
and said so in the log. The queue is not the only guard: an agent hook wraps up
before its timeout (`hook_budget.HookBudget`), so a timeout is the exception a
hung request causes, not the usual end of a long review.

A process that is killed leaves no door: it loses the turns still waiting, at
most `LLM_MEMORY_REVIEWER_BATCH_TURNS - 1` of them per conversation. A batch of one skips this
module (`register_memory_reviewer_hook` does not install it), so that setting
reproduces the one-run-per-turn behaviour exactly.

The state is a field of one `ReviewBatch`, and a `ReviewBatch` belongs to the
hook manager that registered it: nothing here is module-level, so a sub-agent's
hooks (which the matchers already exclude) and another chat's manager cannot
reach it.
"""

from __future__ import annotations

import dataclasses
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

from zrb.config.config import CFG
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
from zrb.llm.capabilities.hook.execution.hook_deadline import hook_deadline_share
from zrb.llm.contracts.shared.ambient_state import get_session_ownership_key

if TYPE_CHECKING:
    from zrb.llm.capabilities.hook.contracts.interface import HookCallable, HookContext

logger = logging.getLogger(__name__)

FLUSH_NAME = "memory-review-flush"

# How many runs a turn is given before it is dropped: the first, and one more
# after a timeout or a failure. A third would pay the same transcript again for
# a review that has twice not finished.
_MAX_REVIEW_ATTEMPTS = 2


@dataclass(frozen=True)
class PendingTurn:
    """One completed turn waiting for its review: the messages and when it ran."""

    messages: list
    started_at: str | None
    ended_at: str | None
    # Reviews of this turn that did not finish.
    attempts: int = 0

    @property
    def day(self) -> str:
        """The date the turn ended on, as the note files it (`YYYY-MM-DD`)."""
        return (self.ended_at or "")[:10]


class ReviewBatch:
    """The turns not reviewed yet, per conversation, and the reviewer that reads them."""

    def __init__(self, review: "HookCallable") -> None:
        # The reviewer as registered: its matchers still guard the call, which is
        # why a batch's payload carries `memory_due` and `nested_run` too.
        self._review = review
        self._pending: dict[str, list[PendingTurn]] = {}

    async def collect_turn(self, context: "HookContext") -> HookResult:
        """`Stop`: hold the turn, and review the batch once it is full."""
        data = context.event_data if isinstance(context.event_data, dict) else {}
        messages = data.get("turn") or data.get("history")
        if data.get("nested_run") or not messages:
            # Not a turn this batch can describe (a lane's Stop, or a payload with
            # no transcript): the reviewer reads the event as it always did.
            return await self._review(context)
        turn = PendingTurn(
            messages=list(messages),
            started_at=_text_or_none(data.get("turn_started_at")),
            ended_at=_text_or_none(data.get("turn_ended_at")),
        )
        pending = self._pending.setdefault(get_session_ownership_key(), [])
        batches: list[list[PendingTurn]] = []
        size = CFG.LLM_MEMORY_REVIEWER_BATCH_TURNS
        if pending and pending[-1].day != turn.day:
            batches.extend(_split(_take(pending), size))
        pending.append(turn)
        if len(pending) >= size:
            # Split, not taken whole: turns handed back by a review that did not
            # finish wait in front of the new one, and a batch is never larger
            # than the setting or longer than a day.
            batches.extend(_split(_take(pending), size))
        return await self._review_batches(context, batches)

    async def flush_pending(self, context: "HookContext") -> HookResult:
        """`PostCompact`, `Idle`, `SessionEnd`: review what is waiting, now."""
        data = context.event_data if isinstance(context.event_data, dict) else {}
        if context.event is HookEvent.POST_COMPACT and not data.get("compacted"):
            # `PostCompact` fires on every turn; only one that replaced history
            # is a compaction.
            return HookResult()
        # Only the queue of the conversation this event belongs to: the review runs
        # under this event's ambient session and memory context, so another
        # conversation's turns would be read, and their claims filed, under the
        # wrong one.
        waiting = _take(self._pending.pop(get_session_ownership_key(), []))
        if not waiting:
            return HookResult()
        return await self._review_batches(
            context, _split(waiting, CFG.LLM_MEMORY_REVIEWER_BATCH_TURNS)
        )

    async def _review_batches(
        self, context: "HookContext", batches: list[list[PendingTurn]]
    ) -> HookResult:
        """Review *batches* in order; whatever is not reviewed returns to its queue.

        A batch is unreviewed when its review failed, or when the hook was
        cancelled (its timeout, or the exit) while it ran or before it began.
        """
        unreviewed = list(batches)
        failed: list[list[PendingTurn]] = []
        result = HookResult()
        try:
            while unreviewed:
                # One call may review two batches; the second must not read a
                # budget the first has spent.
                with hook_deadline_share(len(unreviewed)):
                    result = await self._review(
                        _create_batch_context(context, unreviewed[0])
                    )
                reviewed = unreviewed.pop(0)
                if not result.success:
                    failed.append(reviewed)
        except BaseException:
            self._requeue([turn for batch in (*failed, *unreviewed) for turn in batch])
            raise
        self._requeue([turn for batch in failed for turn in batch])
        return result

    def _requeue(self, turns: list[PendingTurn]) -> None:
        """Put *turns* back in front of their queue, each with a run fewer to spend."""
        retry = [
            dataclasses.replace(turn, attempts=turn.attempts + 1)
            for turn in turns
            if turn.attempts + 1 < _MAX_REVIEW_ATTEMPTS
        ]
        dropped = len(turns) - len(retry)
        if retry:
            logger.warning(
                "Memory review of %d turn(s) did not finish; they wait for the "
                "next review.",
                len(retry),
            )
            self._pending.setdefault(get_session_ownership_key(), [])[:0] = retry
        if dropped:
            logger.warning(
                "Memory review of %d turn(s) did not finish %d times; dropped.",
                dropped,
                _MAX_REVIEW_ATTEMPTS,
            )


def _take(pending: list[PendingTurn]) -> list[PendingTurn]:
    """Everything in *pending*, which is left empty."""
    taken = list(pending)
    pending.clear()
    return taken


def _split(turns: list[PendingTurn], size: int) -> list[list[PendingTurn]]:
    """*turns* in batches of at most *size*, none crossing from one day to the next."""
    batches: list[list[PendingTurn]] = []
    for turn in turns:
        if batches and len(batches[-1]) < size and batches[-1][-1].day == turn.day:
            batches[-1].append(turn)
        else:
            batches.append([turn])
    return batches


def _text_or_none(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _create_batch_context(
    context: "HookContext", turns: list[PendingTurn]
) -> "HookContext":
    """The `Stop` the reviewer is handed for *turns*, as if they were one event.

    A batch of one is the payload the reviewer always had. A larger one adds
    `turns` (one message list per turn, oldest first) beside `turn`, the whole
    run of messages, so a reader that knows only `turn` still sees every message.
    The span is the first turn's start to the last turn's end.
    """
    event_data: dict[str, object] = {
        "turn": [message for turn in turns for message in turn.messages],
        "turn_started_at": turns[0].started_at,
        "turn_ended_at": turns[-1].ended_at,
        "memory_due": True,
        "nested_run": False,
    }
    if len(turns) > 1:
        event_data["turns"] = [turn.messages for turn in turns]
    return dataclasses.replace(
        context,
        event=HookEvent.STOP,
        event_data=event_data,
        last_assistant_message=None,
    )


def create_review_flush_hook_config() -> HookConfig:
    """The hook that reviews what waits, when a turn is not what ends the wait.

    It builds no agent: the `AgentHookConfig` is the shape registration needs,
    and the callable swapped in is `ReviewBatch.flush_pending`. Its timeout is
    the reviewer's, because quitting waits an agent hook's own timeout and this
    is the hook that holds the reviewer's run at that moment.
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
