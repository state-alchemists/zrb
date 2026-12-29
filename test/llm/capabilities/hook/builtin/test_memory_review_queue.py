"""The memory review queue is a session receipt: it outlives the process that wrote it.

A restarted process is a fresh `HookManager` reading the same store, and a killed
review is a claim naming a process that is no longer running. Both are driven
through the registration and background dispatch a chat uses.
"""

import os
import re
import subprocess
import sys

import psutil
import pytest

import zrb
from zrb.config.config import CFG
from zrb.llm.capabilities.hook.builtin.memory_review_queue import (
    PendingTurn,
    open_queue,
)
from zrb.llm.capabilities.hook.contracts.types import HookEvent
from zrb.llm.contracts.memory import paths
from zrb.llm.contracts.memory.receipt import TurnSection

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


def _section(text: str) -> TurnSection:
    """One distilled turn, as a receipt section holds it."""
    return TurnSection(date="2026-12-25", start="09:59", end="10:00", user=text)


def _user_line(text: str) -> str:
    found = re.search(r"^- user: (.*)$", text, re.M)
    return found.group(1) if found else ""


def _queued_texts() -> list[str]:
    with open_queue(_KEY) as queue:
        return [_user_line(turn.text) for turn in queue.turns]


def _queue_turn(text: str, attempts: int = 0, claim: str | None = None) -> None:
    with open_queue(_KEY, "the conversation") as queue:
        queue.append(
            PendingTurn(
                section=_section(text),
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
    with open(paths.receipt_path(_KEY), encoding="utf-8") as f:
        assert "status: consolidated" in f.read()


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
async def test_the_receipt_records_the_conversation_name(reviews, monkeypatch):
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
async def test_a_receipt_is_committed_and_the_state_directory_is_not(
    reviews, monkeypatch
):
    monkeypatch.setattr(CFG, "LLM_MEMORY_GIT_ENABLED", True, raising=False)
    manager = _manager(reviews, 3, monkeypatch)

    await _fire(manager, HookEvent.STOP, _stop_payload("one"))
    await _fire(manager, HookEvent.STOP, _stop_payload("two"))

    root = paths.memory_dir()
    assert os.path.exists(paths.receipt_path(_KEY))
    assert os.path.isdir(os.path.join(root, ".git"))
    tracked = subprocess.run(
        ["git", "ls-files"],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines()
    assert any(path.startswith("journal/sessions/") for path in tracked)
    assert not any(path.startswith(".state/") for path in tracked)
    with open(os.path.join(root, ".gitignore"), encoding="utf-8") as f:
        entries = f.read().splitlines()
    # The machine's bookkeeping stays out of the repository; a receipt stays in.
    assert ".state/" in entries
    assert not [entry for entry in entries if "journal" in entry or "sessions" in entry]


@pytest.mark.asyncio
async def test_an_unreadable_receipt_is_left_alone_and_the_turn_reviewed_now(
    reviews, monkeypatch
):
    path = paths.receipt_path(_KEY)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write("{not a receipt")
    manager = _manager(reviews, 3, monkeypatch)

    await _fire(manager, HookEvent.STOP, _stop_payload("one"))

    assert reviews.turn_texts == [["one"]]
    with open(path, encoding="utf-8") as f:
        assert f.read() == "{not a receipt"


def test_a_receipt_survives_a_new_interpreter(tmp_path):
    """Not a manager restarted in-process: another Python reads what this one wrote."""
    _queue_turn("written here")
    script = (
        "from zrb.llm.capabilities.hook.builtin.memory_review_queue import open_queue\n"
        "with open_queue('default') as q:\n"
        "    print([t.text for t in q.turns])\n"
    )
    env = {**os.environ, "ZRB_LLM_MEMORY_DIR": CFG.LLM_MEMORY_DIR}
    # The child reads this tree's code, not whichever `zrb` happens to be
    # installed: the point is that a new interpreter reads what this one wrote.
    env["PYTHONPATH"] = os.pathsep.join(
        filter(
            None,
            [os.path.dirname(os.path.dirname(zrb.__file__)), env.get("PYTHONPATH")],
        )
    )
    result = subprocess.run(
        [sys.executable, "-c", script], env=env, capture_output=True, text=True
    )
    assert "user: written here" in result.stdout, result.stderr


def test_two_identical_turns_in_the_same_minute_stay_distinct():
    """Settling one turn must never settle an identical neighbour queued beside it."""
    first = PendingTurn(
        section=_section("hello"),
        started_at="2026-12-25T09:59:00+07:00",
        ended_at="2026-12-25T10:00:00+07:00",
    )
    second = PendingTurn(
        section=_section("hello"),
        started_at="2026-12-25T09:59:00+07:00",
        ended_at="2026-12-25T10:00:00+07:00",
    )
    assert first.id != second.id
    with open_queue(_KEY, "identical turns") as queue:
        queue.append(first)
        queue.append(second)

    with open_queue(_KEY) as queue:
        assert len(queue.turns) == 2
        assert queue.turns[0].id != queue.turns[1].id
        queue.remove([queue.turns[0]])

    with open_queue(_KEY) as queue:
        assert len(queue.turns) == 1
        assert queue.turns[0].id == second.id


@pytest.mark.asyncio
async def test_failed_first_batch_releases_trailing_batches_unpenalized(
    reviews, monkeypatch
):
    """When batch 1 fails, all its turns keep their attempt; only later batches refund."""
    monkeypatch.setattr(CFG, "LLM_MEMORY_REVIEWER_BATCH_TURNS", 2, raising=False)
    for text in ("first", "second", "third"):
        _queue_turn(text)

    failing = _scripted_manager(reviews, ["fail"], 2, monkeypatch)
    await _fire(failing, HookEvent.SESSION_END, {"reason": "exit"})

    with open_queue(_KEY) as queue:
        waiting = queue.list_waiting()
        assert len(waiting) == 3
        # Batch 1 ([first, second]) was passed to the reviewer and failed: both keep attempts=1.
        assert waiting[0].attempts == 1
        assert waiting[1].attempts == 1
        # Batch 2 ([third]) was never started: claim cleared and attempt refunded.
        assert waiting[2].attempts == 0
        assert all(turn.claim is None for turn in waiting)


def test_legacy_pending_json_queue_migrates_into_markdown_receipt():
    """Pre-upgrade `.state/pending/<stem>.json` files are converted rather than lost."""
    import json

    from zrb.llm.capabilities.hook.builtin.memory_review_queue import (
        list_pending_keys,
        open_receipt,
    )

    stem = "0123456789abcdef"
    legacy_dir = os.path.join(paths.memory_dir(), paths.STATE_DIR, "pending")
    os.makedirs(legacy_dir, exist_ok=True)
    legacy_path = os.path.join(legacy_dir, f"{stem}.json")
    with open(legacy_path, "w", encoding="utf-8") as f:
        json.dump(
            {
                "key": "old-chat",
                "name": "upgraded chat",
                "cwd": "/work/zrb",
                "owner": None,
                "turns": [
                    {
                        "id": "legacy-turn-1",
                        "started_at": "2026-12-24T09:00:00+07:00",
                        "ended_at": "2026-12-24T09:05:00+07:00",
                        "attempts": 0,
                        "claim": None,
                        "messages": [
                            {
                                "kind": "request",
                                "parts": [
                                    {
                                        "part_kind": "user-prompt",
                                        "content": "remember the port",
                                    }
                                ],
                            },
                            {
                                "kind": "response",
                                "parts": [
                                    {"part_kind": "tool-call", "tool_name": "Read"},
                                    {"part_kind": "text", "content": "Port is 2222."},
                                ],
                            },
                        ],
                    }
                ],
            },
            f,
        )

    assert stem in list_pending_keys()
    assert not os.path.exists(legacy_path)
    with open_receipt(stem) as queue:
        assert queue.name == "upgraded chat"
        assert queue.cwd == "/work/zrb"
        assert len(queue.turns) == 1
        assert queue.turns[0].id == "legacy-turn-1"
        assert "remember the port" in queue.turns[0].text
        assert "Port is 2222." in queue.turns[0].text
        assert "Read" in queue.turns[0].text
