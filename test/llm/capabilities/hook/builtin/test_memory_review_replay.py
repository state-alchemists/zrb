"""The next session reviews what a quit left queued, before its first prompt.

The quit no longer waits for the memory review, so a fresh session reads every
queue an ended conversation left, under the name it was recorded with, dated by
the turns. Driven through the registration a chat uses, with a stub reviewer.
"""

import asyncio
import os
import re
from datetime import date
from unittest.mock import patch

import psutil
import pytest

from zrb.config.config import CFG
from zrb.llm.capabilities.hook.builtin.memory_review_queue import (
    PendingTurn,
    open_queue,
)
from zrb.llm.capabilities.hook.builtin.memory_reviewer import (
    register_memory_reviewer_hook,
    replay_memory_reviews,
)
from zrb.llm.capabilities.hook.builtin.memory_reviewer_note import create_reviewer_note
from zrb.llm.capabilities.hook.builtin.memory_week import week_note_request
from zrb.llm.capabilities.hook.contracts.interface import HookContext, HookResult
from zrb.llm.capabilities.hook.contracts.schema import AgentHookConfig
from zrb.llm.capabilities.hook.contracts.types import HookEvent
from zrb.llm.capabilities.hook.manager import HookManager
from zrb.llm.contracts.memory import paths, store
from zrb.llm.contracts.memory.model import Diary
from zrb.llm.contracts.memory.receipt import TurnSection
from zrb.llm.contracts.shared.ambient_state import get_session_ownership_key

from .test_memory_review_batch import (  # noqa: F401 (fixtures are collected here)
    _memory_on,
    _turn,
)


class _Replays:
    """The reviewer's stand-in: what each run saw, and what it would date."""

    def __init__(self, outcome: str = "ok") -> None:
        self.outcome = outcome
        self.runs: list[dict] = []

    def builder(self, config: AgentHookConfig, name: str = ""):
        async def reviewer(context: HookContext) -> HookResult:
            data = context.event_data
            receipts = data.get("receipts") or []
            self.runs.append(
                {
                    "texts": re.findall(r"^- user: (.*)$", "\n".join(receipts), re.M),
                    "name": data.get("conversation_name"),
                    "today": store.today(),
                    "note": create_reviewer_note(context),
                    "cwd": context.cwd,
                }
            )
            if self.outcome == "hang":
                await asyncio.sleep(3600)
            if self.outcome == "fail":
                return HookResult(success=False)
            if self.outcome == "write-diary":
                store.save_diary(Diary(id=store.today(), claim="Sunday was quiet."))
            return HookResult()

        return reviewer


def _session(replays: _Replays, monkeypatch, batch_turns: int = 3) -> HookManager:
    monkeypatch.setattr(CFG, "LLM_MEMORY_REVIEWER_BATCH_TURNS", batch_turns)
    manager = HookManager(search_dirs=[])
    with patch(
        "zrb.llm.capabilities.hook.manager.manager.get_agent_hook_builder",
        return_value=replays.builder,
    ):
        register_memory_reviewer_hook(manager)
    return manager


def _leave(
    key: str,
    name: str,
    text: str,
    ended: str = "2026-12-25T10:00:00+07:00",
    owner: str | None = None,
    cwd: str = "",
) -> None:
    """A turn a conversation queued and never had reviewed."""
    with open_queue(key, name) as queue:
        queue.owner = owner
        queue.cwd = cwd
        queue.append(
            PendingTurn(
                section=TurnSection(
                    date=ended[:10],
                    start=ended[11:16],
                    end=ended[11:16],
                    user=text,
                ),
                started_at=ended,
                ended_at=ended,
            )
        )


def _queued(key: str) -> list[PendingTurn]:
    with open_queue(key) as queue:
        return list(queue.turns)


@pytest.mark.asyncio
async def test_a_new_session_reviews_every_queue_an_ended_conversation_left(
    monkeypatch,
):
    _leave("fix-build", "fix the build", "one")
    _leave("fix-build", "fix the build", "two")
    _leave("web:42", "plan the trip", "three", ended="2026-12-24T09:00:00+07:00")
    replays = _Replays()

    reviewed = await replay_memory_reviews(_session(replays, monkeypatch))

    assert reviewed == 3
    # Oldest queue first, each under the name it was recorded with.
    assert [(run["texts"], run["name"]) for run in replays.runs] == [
        (["three"], "plan the trip"),
        (["one", "two"], "fix the build"),
    ]
    assert "`plan the trip`, which has ended" in replays.runs[0]["note"]
    assert os.listdir(paths.sessions_dir()) != []


@pytest.mark.asyncio
async def test_a_queue_another_running_conversation_owns_is_left_to_it(monkeypatch):
    parent = psutil.Process(os.getppid())
    _leave("live", "still open", "theirs", owner=f"{parent.pid}:{parent.create_time()}")
    _leave("ended", "closed", "ours", owner=f"{os.getpid()}:1.0")
    replays = _Replays()

    await replay_memory_reviews(_session(replays, monkeypatch))

    assert [run["texts"] for run in replays.runs] == [["ours"]]
    assert [turn.attempts for turn in _queued("live")] == [0]


@pytest.mark.parametrize(
    "event, is_released",
    [(HookEvent.SESSION_END, True), (HookEvent.IDLE, False)],
    ids=["session-end-releases", "idle-keeps"],
)
@pytest.mark.asyncio
async def test_a_conversation_that_ends_gives_up_its_queue(
    monkeypatch, event, is_released
):
    """A web server outlives its conversations: their queues must not stay its."""
    me = psutil.Process()
    owner = f"{me.pid}:{me.create_time()}"
    _leave(get_session_ownership_key(), "web chat", "cut", owner=owner)
    manager = _session(_Replays("fail"), monkeypatch)

    await manager.execute_hooks(event, {})
    await manager.shutdown(drain=True)

    with open_queue(get_session_ownership_key()) as queue:
        assert queue.owner == (None if is_released else owner)
        # The flush's review failed: the turn waits for the next session.
        assert [turn.attempts for turn in queue.list_waiting()] == [1]


@pytest.mark.asyncio
async def test_a_turn_quit_before_midnight_is_dated_by_its_own_day(monkeypatch):
    """Quit at 23:58, replay at 00:05: the claim belongs to yesterday."""
    _leave("late", "late night", "late", ended="2026-12-24T23:58:00+07:00")
    replays = _Replays()

    await replay_memory_reviews(_session(replays, monkeypatch))

    (run,) = replays.runs
    assert run["today"] == "2026-12-24"
    assert "Today is `2026-12-24`" in run["note"]


@pytest.mark.asyncio
async def test_a_monday_replay_of_a_sunday_queue_completes_the_week(monkeypatch):
    for day in range(21, 27):  # Monday 2026-12-21 to Saturday 2026-12-26
        store.save_diary(Diary(id=f"2026-12-{day}", claim=f"Day {day} happened."))
    _leave("sunday", "sunday work", "sunday", ended="2026-12-27T20:00:00+07:00")
    replays = _Replays(outcome="write-diary")

    await replay_memory_reviews(_session(replays, monkeypatch))

    request = week_note_request("2026-12-28")
    assert request is not None
    week, material = request
    assert week == "2026-W52"
    assert "7 of 7 days written" in material


@pytest.mark.asyncio
async def test_a_replay_cut_at_its_budget_spends_only_the_batch_under_review(
    monkeypatch,
):
    """Starting and leaving twice must not drop turns no review ever read."""
    monkeypatch.setattr(CFG, "LLM_MEMORY_REVIEW_REPLAY_SECONDS", 1)
    _leave("first", "first", "a", ended="2026-12-24T09:00:00+07:00")
    _leave("second", "second", "b")

    for _session_start in range(2):
        replays = _Replays(outcome="hang")
        reviewed = await replay_memory_reviews(_session(replays, monkeypatch))
        assert reviewed == 0
        assert [run["texts"] for run in replays.runs] == [["a"]]
        if _session_start == 0:
            (turn,) = _queued("first")
            assert turn.claim is None and turn.attempts == 1

    # The batch that was under review twice has had its two runs; the queue
    # behind it was never claimed, so it waits with every attempt left.
    assert _queued("first") == []
    (turn,) = _queued("second")
    assert turn.claim is None and turn.attempts == 0


@pytest.mark.asyncio
async def test_a_failed_review_is_not_counted_and_its_queue_is_left(monkeypatch):
    _leave("failing", "failing", "a", ended="2026-12-24T09:00:00+07:00")
    _leave("failing", "failing", "b", ended="2026-12-24T09:00:00+07:00")
    replays = _Replays(outcome="fail")

    reviewed = await replay_memory_reviews(_session(replays, monkeypatch, 1))

    # One failed run, then the replay moves on: retrying at once would spend
    # the batch's last attempt in the same replay.
    assert reviewed == 0
    assert [run["texts"] for run in replays.runs] == [["a"]]
    # Each turn counts its own reviews: the second waited while no review read
    # it, so it carries no attempt — and it is reviewed all the same.
    assert [turn.attempts for turn in _queued("failing")] == [1, 0]


@pytest.mark.asyncio
async def test_a_replay_reviews_in_the_directory_the_conversation_ran_in(
    monkeypatch,
):
    _leave("elsewhere", "other project", "a", cwd="/work/other-project")
    replays = _Replays()

    await replay_memory_reviews(_session(replays, monkeypatch))

    (run,) = replays.runs
    assert run["cwd"] == "/work/other-project"
    assert "They ran in `/work/other-project`" in run["note"]


@pytest.mark.asyncio
async def test_a_session_with_a_batch_of_one_still_replays_what_was_left(
    monkeypatch,
):
    _leave("left", "left", "a")
    replays = _Replays()

    reviewed = await replay_memory_reviews(_session(replays, monkeypatch, 1))

    assert reviewed == 1 and [run["texts"] for run in replays.runs] == [["a"]]


@pytest.mark.asyncio
async def test_a_session_without_the_reviewer_replays_nothing(monkeypatch):
    monkeypatch.setattr(CFG, "LLM_MEMORY_REVIEWER_ENABLED", False, raising=False)
    _leave("left", "left", "a")
    replays = _Replays()

    reviewed = await replay_memory_reviews(_session(replays, monkeypatch))

    assert reviewed == 0 and replays.runs == []
    assert len(_queued("left")) == 1


def test_as_of_dates_a_log_line_by_the_turn(monkeypatch):
    with store.as_of("2026-12-24"):
        assert store.today() == "2026-12-24"
        store.append_log("replayed")
    assert store.log_lines("2026-12-24")
    # Outside the block the clock is the real one again.
    assert store.today() == date.today().isoformat()


def test_a_retirement_inside_a_review_is_dated_by_the_turn():
    """`Forget` during a replay stamps the day the turns ran, not the replay's."""
    from zrb.llm.capabilities.tool.memory.forget import _retire_entry

    entry = Diary(id="2026-12-24", claim="A day.")
    with store.as_of("2026-12-24"):
        _retire_entry(entry, "wrong")

    assert entry.retired_on == "2026-12-24"
