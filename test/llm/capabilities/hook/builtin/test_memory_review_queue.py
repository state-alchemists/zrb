"""The memory review queue is a file: it outlives the process that wrote it.

A restarted process is a fresh `HookManager` reading the same store, and a killed
review is a claim naming a process that is no longer running. Both are driven
through the registration and background dispatch a chat uses.
"""

import os
import subprocess
import sys

import psutil
import pytest

from zrb.config.config import CFG
from zrb.llm.capabilities.hook.builtin.memory_review_queue import (
    PendingTurn,
    open_queue,
)
from zrb.llm.capabilities.hook.contracts.types import HookEvent
from zrb.llm.contracts.memory import paths

from .test_memory_review_batch import (  # noqa: F401 (fixtures are collected here)
    _fire,
    _manager,
    _memory_on,
    _Reviews,
    _stop_payload,
    _turn,
    reviews,
)
from .test_memory_review_retry import _scripted_manager

_KEY = "default"


def _queued_texts() -> list[str]:
    with open_queue(_KEY) as queue:
        return [turn.messages[0].parts[0].content for turn in queue.turns]


def _queue_turn(text: str, attempts: int = 0, claim: str | None = None) -> None:
    with open_queue(_KEY, "the conversation") as queue:
        queue.append(
            PendingTurn(
                messages=_turn(text),
                started_at="2026-12-25T09:59:00+07:00",
                ended_at="2026-12-25T10:00:00+07:00",
                attempts=attempts,
                claim=claim,
            )
        )


def _dead_claim() -> str:
    """A claim naming a pid that is running, but started at another time: a reuse."""
    return f"{os.getpid()}:1.0"


@pytest.mark.asyncio
async def test_turns_waiting_at_a_kill_are_reviewed_by_the_next_process(
    reviews, monkeypatch
):
    killed = _manager(_Reviews(), 3, monkeypatch)
    await _fire(killed, HookEvent.STOP, _stop_payload("one"))
    await _fire(killed, HookEvent.STOP, _stop_payload("two"))
    del killed  # no SessionEnd: the process is gone

    assert _queued_texts() == ["one", "two"]
    restarted = _manager(reviews, 3, monkeypatch)
    await _fire(restarted, HookEvent.SESSION_END, {"reason": "exit"})

    assert reviews.turn_texts == [["one", "two"]]
    assert not os.path.exists(paths.pending_path(_KEY))


@pytest.mark.asyncio
async def test_the_attempt_count_survives_a_restart(reviews, monkeypatch, caplog):
    """A turn whose review fails twice is dropped once, a restart in between."""
    first = _scripted_manager(reviews, ["fail"], 2, monkeypatch)
    await _fire(first, HookEvent.STOP, _stop_payload("one"))
    await _fire(first, HookEvent.STOP, _stop_payload("two"))
    assert _queued_texts() == ["one", "two"]

    second = _scripted_manager(reviews, ["fail"], 2, monkeypatch)
    with caplog.at_level("WARNING"):
        await _fire(second, HookEvent.SESSION_END, {"reason": "exit"})
        third = _scripted_manager(reviews, [], 2, monkeypatch)
        await _fire(third, HookEvent.SESSION_END, {"reason": "exit"})

    assert reviews.turn_texts == [["one", "two"], ["one", "two"]]
    assert caplog.text.count("dropped") == 1
    assert not os.path.exists(paths.pending_path(_KEY))


@pytest.mark.asyncio
async def test_a_review_killed_halfway_has_spent_its_attempt(
    reviews, monkeypatch, caplog
):
    _queue_turn("killed once", attempts=1, claim=_dead_claim())
    _queue_turn("killed twice", attempts=2, claim=_dead_claim())
    manager = _manager(reviews, 3, monkeypatch)

    with caplog.at_level("WARNING"):
        await _fire(manager, HookEvent.SESSION_END, {"reason": "exit"})

    assert reviews.turn_texts == [["killed once"]]
    assert "dropped" in caplog.text


@pytest.mark.asyncio
async def test_a_turn_another_running_process_reviews_is_left_to_it(
    reviews, monkeypatch
):
    parent = psutil.Process(os.getppid())
    _queue_turn("theirs", attempts=1, claim=f"{parent.pid}:{parent.create_time()}")
    manager = _manager(reviews, 3, monkeypatch)

    await _fire(manager, HookEvent.SESSION_END, {"reason": "exit"})

    assert reviews.runs == []
    assert _queued_texts() == ["theirs"]


@pytest.mark.asyncio
async def test_the_queue_records_the_conversation_name(reviews, monkeypatch):
    monkeypatch.setattr(
        "zrb.llm.capabilities.hook.builtin.memory_review_batch."
        "get_current_context_session",
        lambda: "fix the build",
    )
    manager = _manager(reviews, 3, monkeypatch)
    await _fire(manager, HookEvent.STOP, _stop_payload("one"))

    with open_queue(_KEY) as queue:
        assert queue.name == "fix the build"


@pytest.mark.asyncio
async def test_a_queue_write_is_never_a_commit(reviews, monkeypatch):
    monkeypatch.setattr(CFG, "LLM_MEMORY_GIT_ENABLED", True, raising=False)
    manager = _manager(reviews, 3, monkeypatch)

    await _fire(manager, HookEvent.STOP, _stop_payload("one"))
    await _fire(manager, HookEvent.STOP, _stop_payload("two"))

    root = paths.memory_dir()
    assert os.path.exists(paths.pending_path(_KEY))
    # The store made no repository of its own, so nothing committed anything.
    assert not os.path.exists(os.path.join(root, ".git"))
    with open(os.path.join(root, ".gitignore"), encoding="utf-8") as f:
        assert ".state/" in f.read().splitlines()


@pytest.mark.asyncio
async def test_an_unreadable_queue_is_left_alone_and_the_turn_reviewed_now(
    reviews, monkeypatch
):
    path = paths.pending_path(_KEY)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write("{not json")
    manager = _manager(reviews, 3, monkeypatch)

    await _fire(manager, HookEvent.STOP, _stop_payload("one"))

    assert reviews.turn_texts == [["one"]]
    with open(path, encoding="utf-8") as f:
        assert f.read() == "{not json"


def test_a_queue_survives_a_new_interpreter(tmp_path):
    """Not a manager restarted in-process: another Python reads what this one wrote."""
    _queue_turn("written here")
    script = (
        "from zrb.llm.capabilities.hook.builtin.memory_review_queue import open_queue\n"
        "with open_queue('default') as q:\n"
        "    print([t.messages[0].parts[0].content for t in q.turns])\n"
    )
    env = {**os.environ, "ZRB_LLM_MEMORY_DIR": CFG.LLM_MEMORY_DIR}
    result = subprocess.run(
        [sys.executable, "-c", script], env=env, capture_output=True, text=True
    )
    assert "['written here']" in result.stdout, result.stderr
