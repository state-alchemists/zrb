"""A memory review that did not finish gives its turns back instead of losing them.

The reviewer is fire-and-forget, and the manager cancels it at its timeout. The
batch held its turns only until the review was handed them, so a cancel (or a
failed run) dropped every turn it carried without a word. These drive the same
registration and background dispatch a chat uses, with a stub for the model call.
"""

import asyncio
from unittest.mock import patch

import pytest

from zrb.config.config import CFG
from zrb.llm.capabilities.hook.builtin.memory_review_batch import ReviewBatch
from zrb.llm.capabilities.hook.builtin.memory_reviewer import (
    register_memory_reviewer_hook,
)
from zrb.llm.capabilities.hook.contracts.interface import HookContext, HookResult
from zrb.llm.capabilities.hook.contracts.schema import AgentHookConfig
from zrb.llm.capabilities.hook.contracts.types import HookEvent
from zrb.llm.capabilities.hook.manager import HookManager

from .test_memory_review_batch import (  # noqa: F401 (fixtures are collected here)
    _fire,
    _memory_on,
    _Reviews,
    _stop_payload,
    reviews,
)


def _scripted_manager(
    reviews: _Reviews,
    outcomes: list,
    batch_turns: int,
    monkeypatch,
    *,
    timeout: float = 5.0,
    started: "asyncio.Event | None" = None,
) -> HookManager:
    """A manager whose reviewer does what *outcomes* says, one entry per run.

    An entry is `"hang"` (never returns, so the manager's timeout cancels it),
    `"fail"` (a result that did not succeed) or anything else (a review that
    finished). *started* is set as the hanging review begins, so a test can wait
    for the run instead of waiting out a number.

    The budget is a hang guard, not a measurement: the manager wraps every step
    of the run in it, so it also covers writing the turn to disk and claiming the
    batch, which a loaded runner does far slower than a short budget assumes.
    """
    monkeypatch.setattr(CFG, "LLM_MEMORY_REVIEWER_BATCH_TURNS", batch_turns)
    for module in (
        "zrb.llm.capabilities.hook.builtin.memory_reviewer",
        "zrb.llm.capabilities.hook.builtin.memory_review_batch",
    ):
        monkeypatch.setattr(f"{module}.batch_timeout", lambda base: timeout)
    script = iter(outcomes)

    def builder(config: AgentHookConfig, name: str = ""):
        async def reviewer(context: HookContext) -> HookResult:
            reviews.runs.append(context)
            outcome = next(script, "ok")
            if outcome == "hang":
                if started is not None:
                    started.set()
                await asyncio.sleep(3600)
            return HookResult(success=outcome != "fail")

        return reviewer

    manager = HookManager(search_dirs=[])
    with patch(
        "zrb.llm.capabilities.hook.manager.manager.get_agent_hook_builder",
        return_value=builder,
    ):
        register_memory_reviewer_hook(manager)
    return manager


@pytest.mark.asyncio
async def test_a_review_that_times_out_hands_its_turns_to_the_next_review(
    reviews, monkeypatch, caplog
):
    """The cancel at the timeout used to take the whole batch with it."""
    started = asyncio.Event()
    manager = _scripted_manager(
        reviews, ["hang"], 2, monkeypatch, timeout=3.0, started=started
    )

    with caplog.at_level("WARNING"):
        await _fire(manager, HookEvent.STOP, _stop_payload("one"))
        # No drain here: the hook's own timeout is what has to cancel the
        # review, so nothing may cancel it first.
        await manager.execute_hooks(HookEvent.STOP, _stop_payload("two"))
        pending = list(manager.background_tasks)
        # The review is in flight before anything below is asserted, whatever
        # the runner's load; the timeout then ends it.
        await asyncio.wait_for(started.wait(), timeout=30)
        await asyncio.wait_for(
            asyncio.gather(*pending, return_exceptions=True), timeout=30
        )

    assert reviews.turn_texts == [["one", "two"]]
    assert "timed out after" in caplog.text
    assert "wait for the next review" in caplog.text

    await _fire(manager, HookEvent.SESSION_END, {"reason": "exit"})

    assert reviews.turn_texts == [["one", "two"], ["one", "two"]]


@pytest.mark.asyncio
async def test_a_review_that_fails_is_tried_once_more_and_then_dropped(
    reviews, monkeypatch, caplog
):
    manager = _scripted_manager(reviews, ["fail", "fail"], 2, monkeypatch)
    await _fire(manager, HookEvent.STOP, _stop_payload("one"))

    with caplog.at_level("WARNING"):
        await _fire(manager, HookEvent.STOP, _stop_payload("two"))
        await _fire(manager, HookEvent.SESSION_END, {"reason": "exit"})
        await _fire(manager, HookEvent.SESSION_END, {"reason": "exit"})

    # A third run would pay the transcript again for a review that twice failed.
    assert reviews.turn_texts == [["one", "two"], ["one", "two"]]
    assert "dropped" in caplog.text


@pytest.mark.asyncio
async def test_turns_handed_back_are_reviewed_ahead_of_new_ones_and_by_the_batch_size(
    reviews, monkeypatch
):
    manager = _scripted_manager(reviews, ["fail"], 2, monkeypatch)
    await _fire(manager, HookEvent.STOP, _stop_payload("one"))
    await _fire(manager, HookEvent.STOP, _stop_payload("two"))

    await _fire(manager, HookEvent.STOP, _stop_payload("three"))
    # The backlog (one, two) and the new turn make three; a batch holds two.
    assert reviews.turn_texts == [["one", "two"], ["one", "two"], ["three"]]


@pytest.mark.asyncio
async def test_a_backlog_never_crosses_midnight_in_one_review(reviews, monkeypatch):
    manager = _scripted_manager(reviews, ["fail"], 3, monkeypatch)
    await _fire(
        manager,
        HookEvent.STOP,
        _stop_payload("late", ended="2026-12-24T23:58:00+07:00"),
    )
    await _fire(manager, HookEvent.IDLE, {})  # fails: "late" is handed back
    await _fire(
        manager,
        HookEvent.STOP,
        _stop_payload("early", ended="2026-12-25T00:02:00+07:00"),
    )

    # The day changed between the backlog and the new turn: two reviews.
    assert reviews.turn_texts == [["late"], ["late"]]
    await _fire(manager, HookEvent.SESSION_END, {"reason": "exit"})
    assert reviews.turn_texts[-1] == ["early"]


@pytest.mark.asyncio
async def test_a_cancelled_review_waits_in_front_of_the_turns_that_came_after(
    monkeypatch,
):
    """The turns that were under review come back first, then the newer ones."""
    runs: list[list[str]] = []
    gate = asyncio.Event()
    reviewing = asyncio.Event()

    async def review(context: HookContext) -> HookResult:
        data = context.event_data
        receipts = "\n".join(data.get("receipts") or [])
        texts = [
            line[len("- user: ") :]
            for line in receipts.splitlines()
            if line.startswith("- user: ")
        ]
        runs.append(texts)
        if len(runs) == 1:
            reviewing.set()
            await gate.wait()
        return HookResult()

    monkeypatch.setattr(CFG, "LLM_MEMORY_REVIEWER_BATCH_TURNS", 2)
    batch = ReviewBatch(review)

    async def collect(text: str) -> HookResult:
        return await batch.collect_turn(
            HookContext(event=HookEvent.STOP, event_data=_stop_payload(text))
        )

    await collect("t1")
    running = asyncio.create_task(collect("t2"))  # blocks in its review
    # The claim is written in a thread, so one tick is not enough to reach it.
    await asyncio.wait_for(reviewing.wait(), timeout=5)
    await collect("t3")  # waits: the batch is under review
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running

    # t1, t2 are back in front of t3; the next turn makes two batches.
    await collect("t4")

    assert runs == [["t1", "t2"], ["t1", "t2"], ["t3", "t4"]]
