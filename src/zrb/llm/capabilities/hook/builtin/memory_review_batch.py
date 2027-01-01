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
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, TypeVar

from zrb.config.config import CFG
from zrb.llm.capabilities.hook.builtin.memory_review_queue import (
    PendingTurn,
    list_pending_keys,
    open_receipt,
)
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
from zrb.llm.contracts.memory.receipt import (
    TurnSection,
    clock,
    first_line,
)
from zrb.llm.contracts.shared.ambient_state import (
    get_current_context_session,
    get_effective_cwd,
    get_session_ownership_key,
    in_working_dir,
)
from zrb.llm.contracts.shared.input_source import INPUT_CHANNEL_KEY, is_user_request
from zrb.llm.contracts.util.live_context_block import split_live_context

if TYPE_CHECKING:
    from collections.abc import Callable

    from zrb.llm.capabilities.hook.contracts.interface import HookCallable, HookContext

logger = logging.getLogger(__name__)

_Claimed = TypeVar("_Claimed")

FLUSH_NAME = "memory-review-flush"

# A sensing plugin's nudge carries this explicit marker; unlike `[SYSTEM ...]`,
# it never collides with something a person would type.
_NUDGE_NOTE_RE = re.compile(r"\s*\[[^\]\n]*not typed by the user[^\]\n]*\]")

# A system-authored part merged alongside typed words in the same request
# (matches `finish_nudge_request._SYSTEM_NOTE_RE`). Used only to prefer a
# non-marker part when one sits beside it in the same request — never to
# discard a user's sole prompt.
_SYSTEM_NOTE_RE = re.compile(
    r"\s*(?:\[SYSTEM[\] ]|\[[^\]\n]*not typed by the user[^\]\n]*\])"
)


class ReviewBatch:
    """The reviewer, and when it reads the turns its conversation's queue holds."""

    def __init__(self, review: "HookCallable") -> None:
        # The reviewer as registered: its matchers still guard the call, which is
        # why a batch's payload carries `memory_due` and `nested_run` too.
        self._review = review

    async def collect_turn(self, context: "HookContext") -> HookResult:
        """`Stop`: file the turn's receipt section, and review once the batch is full."""
        data = context.event_data if isinstance(context.event_data, dict) else {}
        turn_messages = data.get("turn")
        messages = turn_messages or data.get("history")
        from_history = not turn_messages and bool(data.get("history"))
        if data.get("nested_run") or not messages:
            # Not a turn this batch can describe (a lane's Stop, or a payload with
            # no transcript): the reviewer reads the event as it always did.
            with in_working_dir(context.cwd):
                return await self._review(context)
        turn = _distill_turn(
            list(messages),
            _text_or_none(data.get("turn_started_at")),
            _text_or_none(data.get("turn_ended_at")),
            from_history=from_history,
        )
        stem = paths.receipt_stem(get_session_ownership_key())
        name = get_current_context_session()
        cwd = get_effective_cwd(context.cwd)
        try:
            batches = await _claim_off_loop(
                lambda: _queue_turn(stem, name, cwd, turn),
                lambda claimed: _release_batches(stem, claimed),
            )
        except (OSError, ValueError, TypeError) as error:
            # A receipt that cannot be written must not cost the turn: it is
            # reviewed now, alone, as a batch of one would be.
            logger.warning("Memory review queue unavailable (%s).", error)
            with in_working_dir(cwd):
                return await self._review(_create_batch_context(context, [turn], stem))
        return await self._review_batches(context, stem, batches)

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
        key = paths.receipt_stem(get_session_ownership_key())
        has_ended = context.event is HookEvent.SESSION_END
        try:
            recorded_cwd, batches = await _claim_off_loop(
                lambda: _claim_waiting(key, has_ended),
                lambda claimed: _release_batches(key, claimed[1]),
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
            queues = await asyncio.to_thread(_list_replayable)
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

    async def _replay_queue(self, context: "HookContext", key: str) -> int:
        """Review *key*'s queue a batch at a time; how many turns were reviewed."""
        reviewed = 0
        while True:
            try:
                claimed = await _claim_off_loop(
                    lambda: _claim_next_batch(key), _release_claimed_batch
                )
            except OSError as error:
                logger.warning("Memory review queue unavailable (%s).", error)
                return reviewed
            if claimed is None:
                return reviewed
            result = await self._review_batches(
                dataclasses.replace(context, cwd=claimed.cwd or context.cwd),
                key,
                [claimed.batch],
                claimed.name,
            )
            if not result.success:
                # Released and waiting again: claiming it at once would spend
                # its last attempt in this same replay.
                return reviewed
            reviewed += len(claimed.batch)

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
                current_batch = remaining_batches[0]
                in_flight = current_batch
                # One call may review two batches; the second must not read a
                # budget the first has spent.
                with (
                    hook_deadline_share(len(remaining_batches)),
                    store.as_of(current_batch[-1].day),
                    in_working_dir(context.cwd),
                ):
                    result = await self._review(
                        _create_batch_context(
                            context, current_batch, key, conversation_name
                        )
                    )
                in_flight = None
                if not result.success:
                    # Release every turn in the failed batch (preserving its
                    # attempt count) and unclaim only later batches that were
                    # never passed to the reviewer (refunding their attempt).
                    await asyncio.to_thread(
                        _settle,
                        key,
                        reviewed=[],
                        failed_turns=current_batch,
                        unstarted_turns=_flatten_batches(remaining_batches[1:]),
                    )
                    remaining_batches.clear()
                    return result
                await asyncio.to_thread(
                    _settle, key, reviewed=current_batch, failed_turns=[]
                )
                remaining_batches.pop(0)
        except BaseException:
            # On the loop, not in a thread: a cancelled task gets no second await
            # it can count on, and the release is one small file.
            _settle_after_interrupt(key, remaining_batches, in_flight, result.success)
            raise
        return result


def _queue_turn(
    key: str, name: str, cwd: str, turn: PendingTurn
) -> list[list[PendingTurn]]:
    """Append *turn* to *key*'s queue; the batches it completes, claimed."""
    size = CFG.LLM_MEMORY_REVIEWER_BATCH_TURNS
    with open_receipt(key, name) as queue:
        queue.take_ownership()
        # Where the conversation runs: a replay in another project reads the
        # turns' relative paths against this, not its own directory.
        queue.cwd = cwd
        waiting = queue.list_waiting()
        batches: list[list[PendingTurn]] = []
        if waiting and waiting[-1].day != turn.day:
            batches.extend(_split(waiting, size))
            waiting = []
        queue.append(turn)
        waiting.append(turn)
        if len(waiting) >= size:
            # Split, not taken whole: turns handed back by a review that did not
            # finish wait in front of the new one, and a batch is never larger
            # than the setting or longer than a day.
            batches.extend(_split(waiting, size))
        return queue.claim(batches)


def _claim_waiting(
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
        return (
            queue.cwd,
            queue.claim(
                _split(queue.list_waiting(), CFG.LLM_MEMORY_REVIEWER_BATCH_TURNS)
            ),
        )


@dataclass(frozen=True)
class _ClaimedBatch:
    """The batch a replay holds, with where its conversation ran and its name."""

    key: str
    name: str
    cwd: str
    batch: list[PendingTurn]


def _list_replayable() -> list[tuple[str, int]]:
    """``(key, waiting turns)`` of every queue no running conversation owns.

    Oldest first, by the first waiting turn's end. Nothing is claimed here:
    each batch is claimed just before its review (`_claim_next_batch`).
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


def _claim_next_batch(key: str) -> "_ClaimedBatch | None":
    """Claim the oldest waiting batch of *key*'s queue, or `None` when none waits."""
    with open_receipt(key) as queue:
        if queue.is_owned_elsewhere:
            return None
        batches = _split(queue.list_waiting(), CFG.LLM_MEMORY_REVIEWER_BATCH_TURNS)
        if not batches:
            return None
        (batch,) = queue.claim(batches[:1])
        return _ClaimedBatch(key, queue.name, queue.cwd, batch)


def _release_claimed_batch(claimed: "_ClaimedBatch | None") -> None:
    if claimed is not None:
        _release_batches(claimed.key, [claimed.batch])


def _flatten_batches(batches: list[list[PendingTurn]]) -> list[PendingTurn]:
    return [turn for batch in batches for turn in batch]


def _settle_after_interrupt(
    key: str,
    remaining_batches: list[list[PendingTurn]],
    in_flight: list[PendingTurn] | None,
    last_succeeded: bool,
) -> None:
    """Settle remaining batches on cancel without blaming unstarted batches."""
    if not remaining_batches:
        return
    unstarted = _flatten_batches(remaining_batches[1:])
    if in_flight is not None:
        _settle(key, reviewed=[], failed_turns=in_flight, unstarted_turns=unstarted)
        return
    if last_succeeded:
        _settle(
            key,
            reviewed=remaining_batches[0],
            failed_turns=[],
            unstarted_turns=unstarted,
        )
    else:
        _settle(
            key,
            reviewed=[],
            failed_turns=remaining_batches[0],
            unstarted_turns=unstarted,
        )


def _release_batches(key: str, batches: list[list[PendingTurn]]) -> None:
    _settle(
        key,
        reviewed=[],
        failed_turns=[],
        unstarted_turns=_flatten_batches(batches),
    )


def _settle(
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


async def _claim_off_loop(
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


def _release_abandoned(
    job: "asyncio.Future[_Claimed]", release: "Callable[[_Claimed], None]"
) -> None:
    if job.cancelled() or job.exception() is not None:
        return
    release(job.result())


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


def _distill_turn(
    messages: list,
    started_at: str | None,
    ended_at: str | None,
    *,
    from_history: bool = False,
) -> PendingTurn:
    """One turn as a receipt may hold it: its span, and three lines at most.

    The real user prompt (with `<live-context>` stripped and system nudges /
    tool returns skipped), the last thing the agent said, and the tools that
    ran. Nothing is copied from a tool call but its name, and nothing at all
    from a tool's return: the store is read back into a prompt.
    """
    user_text = (
        extract_user_prompt_from_history(messages)
        if from_history
        else extract_user_prompt_from_turn(messages)
    )
    section = TurnSection(
        date=(ended_at or started_at or "")[:10],
        start=clock(started_at),
        end=clock(ended_at),
        user=first_line(user_text),
        agent=first_line(_last_text(messages, "text")),
        tools=_describe_tools(messages),
    )
    return PendingTurn(
        section=section,
        started_at=started_at,
        ended_at=ended_at,
    )


def extract_user_prompt_from_turn(messages: Sequence[object]) -> str:
    """The newest user-steered prompt in *messages*, else its opening user prompt."""
    for message in reversed(messages):
        if is_user_request(message):
            text = _user_prompt_in_message(message, allow_nudge=True)
            if text:
                return text
    for message in messages:
        if _is_unattended_request(message) or _is_tool_return_request(message):
            continue
        text = _user_prompt_in_message(message, allow_nudge=False)
        if text:
            return text
    return ""


def extract_user_prompt_from_history(messages: Sequence[object]) -> str:
    """The newest user prompt in a multi-turn *messages* history."""
    for message in reversed(messages):
        if _is_unattended_request(message):
            continue
        if is_user_request(message):
            text = _user_prompt_in_message(message, allow_nudge=True)
            if text:
                return text
            continue
        if _is_tool_return_request(message):
            continue
        text = _user_prompt_in_message(message, allow_nudge=False)
        if text:
            return text
    return ""


def strip_live_context_text(content: object) -> str:
    """Plain user text from a `user-prompt` part's *content*, without `<live-context>`."""
    if isinstance(content, str):
        return split_live_context(content)[0].strip()
    if isinstance(content, (list, tuple)):
        items = list(content)
        if items and isinstance(items[-1], str):
            message, live_context = split_live_context(items[-1])
            if live_context is not None:
                if message.strip():
                    items[-1] = message
                else:
                    items.pop()
        return " ".join(
            item.strip() for item in items if isinstance(item, str) and item.strip()
        )
    return ""


def _is_unattended_request(message: object) -> bool:
    """Whether *message* carries a non-user channel (background process / session)."""
    metadata = getattr(message, "metadata", None)
    if not isinstance(metadata, Mapping):
        return False
    return INPUT_CHANNEL_KEY in metadata and not is_user_request(message)


def _is_tool_return_request(message: object) -> bool:
    """Whether an unstamped request carries tool returns (e.g. with a round-meter note)."""
    parts = getattr(message, "parts", None) or []
    return any(getattr(part, "part_kind", "") == "tool-return" for part in parts)


def _user_prompt_in_message(message: object, *, allow_nudge: bool) -> str:
    """Extract the user text from *message*'s `user-prompt` parts."""
    texts = [
        text
        for part in getattr(message, "parts", None) or []
        if getattr(part, "part_kind", "") == "user-prompt"
        and (text := strip_live_context_text(getattr(part, "content", "")))
    ]
    if not texts:
        return ""
    typed = [text for text in texts if not _SYSTEM_NOTE_RE.match(text)]
    if typed:
        return typed[-1]
    if allow_nudge:
        return texts[0]
    non_nudge = [text for text in texts if not _NUDGE_NOTE_RE.match(text)]
    return non_nudge[0] if non_nudge else ""


def _last_text(messages: list, part_kind: str) -> str:
    """The text the last part of *part_kind* carried, newest message first."""
    for message in reversed(messages):
        for part in reversed(getattr(message, "parts", None) or []):
            if getattr(part, "part_kind", "") != part_kind:
                continue
            text = _flatten(getattr(part, "content", ""))
            if text.strip():
                return text
    return ""


def _flatten(content: object) -> str:
    """A part's content as text: the strings it holds, and nothing else."""
    if isinstance(content, str):
        return content
    if isinstance(content, (list, tuple)):
        return " ".join(item for item in content if isinstance(item, str))
    return ""


def _describe_tools(messages: list) -> str:
    """`Read, Shell — 3 ok, 1 failed`: the names that ran, and how they ended.

    Names and counts only. A call's arguments are the call, and a return's
    content is the machine's, so neither reaches the page.
    """
    names: list[str] = []
    ok = failed = 0
    for message in messages:
        for part in getattr(message, "parts", None) or []:
            kind = getattr(part, "part_kind", "")
            if kind == "tool-call":
                name = str(getattr(part, "tool_name", "") or "")
                if name and name not in names:
                    names.append(name)
            elif kind == "tool-return":
                if getattr(part, "outcome", "success") == "success":
                    ok += 1
                else:
                    failed += 1
    if not names:
        return ""
    counts = f"{ok} ok" if not failed else f"{ok} ok, {failed} failed"
    return f"{', '.join(names)} \u2014 {counts}"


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
        "receipts": [_receipt_text(key, turns)],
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


def _receipt_text(key: str, turns: list[PendingTurn]) -> str:
    """The turns on *key*'s receipt, as the reviewer reads them (content only)."""
    return "\n\n".join(turn.section.to_content() for turn in turns)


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
