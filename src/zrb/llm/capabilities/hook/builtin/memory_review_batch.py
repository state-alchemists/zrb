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
from zrb.llm.contracts.shared.ambient_state import get_session_ownership_key

if TYPE_CHECKING:
    from zrb.llm.capabilities.hook.contracts.interface import HookCallable, HookContext

FLUSH_NAME = "memory-review-flush"


@dataclass(frozen=True)
class PendingTurn:
    """One completed turn waiting for its review: the messages and when it ran."""

    messages: list
    started_at: str | None
    ended_at: str | None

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
        if pending and pending[-1].day != turn.day:
            batches.append(_take(pending))
        pending.append(turn)
        if len(pending) >= CFG.LLM_MEMORY_REVIEWER_BATCH_TURNS:
            batches.append(_take(pending))
        result = HookResult()
        for batch in batches:
            result = await self._review_batch(context, batch)
        return result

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
        batch = _take(self._pending.pop(get_session_ownership_key(), []))
        if not batch:
            return HookResult()
        return await self._review_batch(context, batch)

    async def _review_batch(
        self, context: "HookContext", turns: list[PendingTurn]
    ) -> HookResult:
        return await self._review(_create_batch_context(context, turns))


def _take(pending: list[PendingTurn]) -> list[PendingTurn]:
    """Everything in *pending*, which is left empty."""
    taken = list(pending)
    pending.clear()
    return taken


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
    run that times out records nothing for any of them.
    """
    return base * (CFG.LLM_MEMORY_REVIEWER_BATCH_TURNS + 1) // 2
