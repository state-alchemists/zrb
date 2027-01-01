"""The memory reviewer in batches: when a turn waits, and every door it leaves by.

Driven through a real `HookManager` with a stub standing in for the reviewer's
agent, so the registration, the matchers and the background dispatch are the ones
a chat uses and only the model call is replaced.
"""

import os
import re
from unittest.mock import patch

import pytest
from pydantic_ai.messages import ModelRequest, UserPromptPart

from zrb.config.config import CFG
from zrb.llm.capabilities.hook.builtin.memory_review_batch import (
    FLUSH_NAME,
    batch_timeout,
    create_review_flush_hook_config,
)
from zrb.llm.capabilities.hook.builtin.memory_review_turn import last_part_text
from zrb.llm.capabilities.hook.builtin.memory_reviewer import (
    create_memory_reviewer_hook_config,
    register_memory_reviewer_hook,
)
from zrb.llm.capabilities.hook.contracts.interface import HookContext, HookResult
from zrb.llm.capabilities.hook.contracts.schema import AgentHookConfig
from zrb.llm.capabilities.hook.contracts.types import HookEvent
from zrb.llm.capabilities.hook.manager import HookManager
from zrb.llm.contracts.memory import paths, store
from zrb.llm.contracts.shared.ambient_state import current_chat_session_id
from zrb.llm.engine.agent.hook_agent import _event_text


@pytest.fixture(autouse=True)
def _memory_on(tmp_path, monkeypatch):
    monkeypatch.setattr(CFG, "LLM_MEMORY_DIR", str(tmp_path / "memory"), raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_ENABLED", True, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_REVIEWER_ENABLED", True, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_GIT_ENABLED", False, raising=False)
    monkeypatch.setattr(CFG, "LLM_MEMORY_LOCK_TIMEOUT", 5.0, raising=False)
    paths.ensure_store()


def _turn(text: str) -> list:
    return [ModelRequest(parts=[UserPromptPart(content=text)])]


def _stop_payload(
    text: str,
    *,
    ended: str = "2026-12-25T10:00:00+07:00",
    started: str = "2026-12-25T09:59:00+07:00",
    nested_run: bool = False,
) -> dict:
    return {
        "turn": _turn(text),
        "turn_started_at": started,
        "turn_ended_at": ended,
        "memory_due": True,
        "nested_run": nested_run,
    }


class _Reviews:
    """The reviewer's stand-in: one entry per run, with the turns it was handed."""

    def __init__(self) -> None:
        self.runs: list[HookContext] = []

    @property
    def turn_texts(self) -> list[list[str]]:
        """The `user:` line of every turn the reviewer was handed.

        A batch arrives as receipts; a batch of one is the unwrapped reviewer,
        which still reads the event's own transcript.
        """
        runs = []
        for context in self.runs:
            receipts = context.event_data.get("receipts")
            if receipts:
                runs.append(re.findall(r"^- user: (.*)$", "\n".join(receipts), re.M))
                continue
            runs.append(
                [last_part_text(context.event_data.get("turn") or [], "user-prompt")]
            )
        return runs


@pytest.fixture
def reviews():
    return _Reviews()


def _manager(reviews: _Reviews, batch_turns: int, monkeypatch) -> HookManager:
    monkeypatch.setattr(CFG, "LLM_MEMORY_REVIEWER_BATCH_TURNS", batch_turns)

    def builder(config: AgentHookConfig, name: str = ""):
        async def reviewer(context: HookContext) -> HookResult:
            reviews.runs.append(context)
            return HookResult()

        return reviewer

    manager = HookManager(search_dirs=[])
    with patch(
        "zrb.llm.capabilities.hook.manager.manager.get_agent_hook_builder",
        return_value=builder,
    ):
        register_memory_reviewer_hook(manager)
    return manager


async def _fire(manager: HookManager, event: HookEvent, payload: dict) -> None:
    await manager.execute_hooks(event, payload)
    # Async hooks are background tasks; the drain is what a quit waits on.
    await manager.shutdown(drain=True)


# ---- threshold -----------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_reviewer_waits_until_the_batch_is_full(reviews, monkeypatch):
    manager = _manager(reviews, 3, monkeypatch)

    await _fire(manager, HookEvent.STOP, _stop_payload("one"))
    await _fire(manager, HookEvent.STOP, _stop_payload("two"))
    assert reviews.runs == []

    await _fire(manager, HookEvent.STOP, _stop_payload("three"))
    assert reviews.turn_texts == [["one", "two", "three"]]

    await _fire(manager, HookEvent.STOP, _stop_payload("four"))
    assert len(reviews.runs) == 1


@pytest.mark.asyncio
async def test_a_batch_carries_the_whole_span_and_the_gate_flags(reviews, monkeypatch):
    manager = _manager(reviews, 2, monkeypatch)

    await _fire(
        manager,
        HookEvent.STOP,
        _stop_payload(
            "one",
            started="2026-12-25T09:00:00+07:00",
            ended="2026-12-25T09:05:00+07:00",
        ),
    )
    await _fire(
        manager,
        HookEvent.STOP,
        _stop_payload(
            "two",
            started="2026-12-25T09:30:00+07:00",
            ended="2026-12-25T09:40:00+07:00",
        ),
    )

    (context,) = reviews.runs
    data = context.event_data
    # The span is read back from the receipt, which holds the day and the minute:
    # the offset a run carried is not part of what a page says.
    assert data["turn_started_at"].startswith("2026-12-25T09:00")
    assert data["turn_ended_at"].startswith("2026-12-25T09:40")
    assert data["memory_due"] is True and data["nested_run"] is False
    # One receipt for the conversation, holding a section per turn.
    (receipt,) = data["receipts"]
    assert re.findall(r"^- user: (.*)$", receipt, re.M) == ["one", "two"]


@pytest.mark.asyncio
async def test_a_turn_ending_on_another_date_never_joins_the_earlier_batch(
    reviews, monkeypatch
):
    """A day's page receives only its own turns: a midnight crossing splits the batch."""
    manager = _manager(reviews, 3, monkeypatch)

    await _fire(
        manager,
        HookEvent.STOP,
        _stop_payload("late", ended="2026-12-24T23:58:00+07:00"),
    )
    await _fire(
        manager,
        HookEvent.STOP,
        _stop_payload("early", ended="2026-12-25T00:02:00+07:00"),
    )

    assert reviews.turn_texts == [["late"]]
    await _fire(manager, HookEvent.SESSION_END, {"reason": "exit"})
    assert reviews.turn_texts == [["late"], ["early"]]


# ---- flush points --------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_compaction_flushes_the_waiting_turns(reviews, monkeypatch):
    manager = _manager(reviews, 3, monkeypatch)
    await _fire(manager, HookEvent.STOP, _stop_payload("one"))
    await _fire(manager, HookEvent.STOP, _stop_payload("two"))

    # `PostCompact` fires on every turn; one that replaced nothing is not a compaction.
    await _fire(manager, HookEvent.POST_COMPACT, {"compacted": False})
    assert reviews.runs == []

    await _fire(manager, HookEvent.POST_COMPACT, {"compacted": True})
    assert reviews.turn_texts == [["one", "two"]]


@pytest.mark.asyncio
async def test_a_turn_the_compaction_dropped_from_history_is_still_reviewed(
    reviews, monkeypatch
):
    """The waiting turn holds its own copy of the messages, not a place in the history.

    Replacing the history cannot cost the reviewer a turn, and the compaction that
    replaced it flushes all the same, so the review does not wait for a quiet that
    may never come.
    """
    manager = _manager(reviews, 3, monkeypatch)
    turn = _stop_payload("one")
    await _fire(manager, HookEvent.STOP, turn)
    history = list(turn["turn"])

    history.clear()  # the summarizer's replacement drops the messages
    await _fire(manager, HookEvent.POST_COMPACT, {"compacted": True})

    assert reviews.turn_texts == [["one"]]


@pytest.mark.asyncio
async def test_a_quiet_spell_flushes_the_waiting_turns(reviews, monkeypatch):
    manager = _manager(reviews, 3, monkeypatch)
    await _fire(manager, HookEvent.STOP, _stop_payload("one"))

    await _fire(manager, HookEvent.IDLE, {"quiet_minutes": 15})

    assert reviews.turn_texts == [["one"]]


@pytest.mark.asyncio
async def test_quitting_flushes_the_waiting_turns(reviews, monkeypatch):
    manager = _manager(reviews, 3, monkeypatch)
    await _fire(manager, HookEvent.STOP, _stop_payload("one"))
    await _fire(manager, HookEvent.STOP, _stop_payload("two"))

    await _fire(manager, HookEvent.SESSION_END, {"reason": "exit"})

    assert reviews.turn_texts == [["one", "two"]]


@pytest.mark.asyncio
async def test_a_flush_with_nothing_waiting_runs_no_review(reviews, monkeypatch):
    manager = _manager(reviews, 3, monkeypatch)

    await _fire(manager, HookEvent.SESSION_END, {"reason": "exit"})
    await _fire(manager, HookEvent.IDLE, {})

    assert reviews.runs == []


@pytest.mark.asyncio
async def test_a_turn_is_reviewed_once(reviews, monkeypatch):
    manager = _manager(reviews, 3, monkeypatch)
    await _fire(manager, HookEvent.STOP, _stop_payload("one"))
    await _fire(manager, HookEvent.IDLE, {})
    await _fire(manager, HookEvent.SESSION_END, {"reason": "exit"})

    assert reviews.turn_texts == [["one"]]


@pytest.mark.asyncio
async def test_a_flushed_single_turn_reads_as_an_ordinary_turn(reviews, monkeypatch):
    """One receipt with one section: the reviewer still reads one turn."""
    manager = _manager(reviews, 3, monkeypatch)
    await _fire(manager, HookEvent.STOP, _stop_payload("one"))
    await _fire(manager, HookEvent.IDLE, {})

    (context,) = reviews.runs
    (receipt,) = context.event_data["receipts"]
    assert len(re.findall(r"^## ", receipt, re.M)) == 1
    assert context.event is HookEvent.STOP


# ---- N = 1 ---------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_batch_of_one_reviews_every_turn_with_the_payload_it_was_given(
    reviews, monkeypatch
):
    manager = _manager(reviews, 1, monkeypatch)

    await _fire(manager, HookEvent.STOP, _stop_payload("one"))
    await _fire(manager, HookEvent.STOP, _stop_payload("two"))

    assert reviews.turn_texts == [["one"], ["two"]]


def test_a_batch_of_one_registers_the_same_hooks_as_a_larger_batch(monkeypatch):
    """The flush stays, so a batch of one still drains a queue left on disk."""
    names = {}
    for batch_turns in (1, 3):
        monkeypatch.setattr(CFG, "LLM_MEMORY_REVIEWER_BATCH_TURNS", batch_turns)
        manager = HookManager(search_dirs=[])
        register_memory_reviewer_hook(manager)
        names[batch_turns] = sorted(
            config.name for config in manager.registry.get_configs().values()
        )

    assert FLUSH_NAME in names[1]
    assert names[1] == names[3]


@pytest.mark.asyncio
async def test_a_queue_left_by_a_larger_batch_is_drained_after_a_switch_to_one(
    reviews, monkeypatch
):
    before = _manager(_Reviews(), 3, monkeypatch)
    await _fire(before, HookEvent.STOP, _stop_payload("queued"))

    after = _manager(reviews, 1, monkeypatch)
    await _fire(after, HookEvent.STOP, _stop_payload("direct"))
    await _fire(after, HookEvent.SESSION_END, {"reason": "exit"})

    assert reviews.turn_texts == [["direct"], ["queued"]]
    receipt_path = paths.receipt_path("default")
    with open(receipt_path, encoding="utf-8") as f:
        assert "status: consolidated" in f.read()


def test_the_reviewer_timeout_is_unchanged_for_a_batch_of_one(monkeypatch):
    monkeypatch.setattr(CFG, "LLM_HOOK_MEMORY_REVIEWER_TIMEOUT", 90)
    monkeypatch.setattr(CFG, "LLM_MEMORY_REVIEWER_BATCH_TURNS", 1)
    assert create_memory_reviewer_hook_config().timeout == 90
    assert batch_timeout(90) == 90


def test_a_batch_gets_half_a_timeout_more_per_extra_turn(monkeypatch):
    monkeypatch.setattr(CFG, "LLM_HOOK_MEMORY_REVIEWER_TIMEOUT", 90)
    monkeypatch.setattr(CFG, "LLM_MEMORY_REVIEWER_BATCH_TURNS", 3)
    assert create_memory_reviewer_hook_config().timeout == 180
    # The flush hook holds the same run at a quit, so quitting waits the same.
    assert create_review_flush_hook_config().timeout == 180


# ---- sub-agents ----------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_sub_agent_neither_batches_nor_flushes_the_parents_turns(
    reviews, monkeypatch
):
    manager = _manager(reviews, 3, monkeypatch)
    await _fire(manager, HookEvent.STOP, _stop_payload("parent"))

    # A lane's own Stop is not a turn to hold; its compaction is not the chat's.
    await _fire(manager, HookEvent.STOP, _stop_payload("lane", nested_run=True))
    await _fire(
        manager, HookEvent.POST_COMPACT, {"compacted": True, "nested_run": True}
    )
    await _fire(manager, HookEvent.IDLE, {"nested_run": True})
    assert reviews.runs == []

    await _fire(manager, HookEvent.SESSION_END, {"reason": "exit"})
    assert reviews.turn_texts == [["parent"]]


@pytest.mark.asyncio
async def test_a_second_manager_of_the_conversation_reads_the_same_queue(
    reviews, monkeypatch
):
    """The queue is the conversation's, not the manager's: a restart inherits it."""
    first = _manager(_Reviews(), 3, monkeypatch)
    second = _manager(reviews, 3, monkeypatch)
    await _fire(first, HookEvent.STOP, _stop_payload("one"))

    await _fire(second, HookEvent.SESSION_END, {"reason": "exit"})

    assert reviews.turn_texts == [["one"]]


# ---- conversations sharing a manager -------------------------------------------


async def _fire_as(
    session_id: str, manager: HookManager, event: HookEvent, payload: dict
) -> None:
    token = current_chat_session_id.set(session_id)
    try:
        await _fire(manager, event, payload)
    finally:
        current_chat_session_id.reset(token)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "event, payload",
    [
        (HookEvent.SESSION_END, {"reason": "exit"}),
        (HookEvent.IDLE, {"quiet_minutes": 15}),
        (HookEvent.POST_COMPACT, {"compacted": True}),
    ],
)
async def test_a_flush_takes_only_its_own_conversations_turns(
    reviews, monkeypatch, event, payload
):
    """B's event never reviews A's turn under B's context, nor drains A's queue."""
    manager = _manager(reviews, 3, monkeypatch)
    await _fire_as("a", manager, HookEvent.STOP, _stop_payload("from-a"))
    await _fire_as("b", manager, HookEvent.STOP, _stop_payload("from-b"))

    await _fire_as("b", manager, event, payload)
    assert reviews.turn_texts == [["from-b"]]

    # A's turn is still waiting, and is reviewed when A's own event arrives.
    await _fire_as("a", manager, HookEvent.IDLE, {})
    assert reviews.turn_texts == [["from-b"], ["from-a"]]


@pytest.mark.asyncio
async def test_a_flush_for_a_conversation_with_nothing_waiting_leaves_others_alone(
    reviews, monkeypatch
):
    manager = _manager(reviews, 3, monkeypatch)
    await _fire_as("a", manager, HookEvent.STOP, _stop_payload("from-a"))

    await _fire_as("b", manager, HookEvent.SESSION_END, {"reason": "exit"})

    assert reviews.runs == []


# ---- what the reviewer reads ---------------------------------------------------


def test_a_batch_renders_each_receipt_under_its_own_heading():
    config = AgentHookConfig(system_prompt="sp")
    context = HookContext(
        event=HookEvent.STOP,
        event_data={"receipts": ["## 09:00–09:05\n- user: alpha"]},
    )

    text = _event_text(context, config)

    assert text.startswith("### Receipt 1 of 1")
    assert "alpha" in text


def test_a_single_turn_renders_without_a_heading():
    config = AgentHookConfig(system_prompt="sp")
    context = HookContext(event=HookEvent.STOP, event_data={"turn": _turn("alpha")})

    assert "### Turn" not in _event_text(context, config)


def test_the_note_dates_a_batch_by_its_whole_span():
    from zrb.llm.capabilities.hook.builtin.memory_reviewer_note import _day_note

    context = HookContext(
        event=HookEvent.STOP,
        event_data={
            "turn_started_at": "2026-12-25T09:00:00+07:00",
            "turn_ended_at": "2026-12-25T09:40:00+07:00",
            "receipts": [
                "## 09:00–09:05\n- user: a\n\n## 09:10–09:20\n- user: b\n\n## 09:30–09:40\n- user: c"
            ],
        },
    )

    assert "the 3 turns ran from 09:00 to 09:40" in _day_note(context)


def test_the_prompt_tells_the_reviewer_it_may_read_several_turns():
    from zrb.llm.contracts.shared.prompt_text import get_prompt

    assert "### Receipt i of n" in get_prompt("memory_reviewer")
