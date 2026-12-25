"""The receiving chat's reader: it says the chat is here, follows the open
conversation, delivers what waits, and stops delivering once other sessions
have started too many turns in a row without the user."""

import asyncio
import json
import time

import pytest

from zrb.llm.capabilities.session_message import inbox_watcher
from zrb.llm.capabilities.session_message.inbox_watcher import SessionInboxWatcher
from zrb.llm.capabilities.session_message.store import (
    HEARTBEAT_SECONDS,
    PRESENCE_TTL_SECONDS,
    SessionMessage,
    count_pending,
    find_presence,
    post_message,
)


@pytest.fixture
def folder(tmp_path, monkeypatch):
    monkeypatch.setenv("ZRB_LLM_SESSION_MESSAGE_DIR", str(tmp_path))
    monkeypatch.setenv("ZRB_LLM_SESSION_MESSAGE_ENABLED", "on")
    monkeypatch.setenv("ZRB_LLM_SESSION_MESSAGE_MAX_CONSECUTIVE", "5")
    return tmp_path


class _Chat:
    """What the watcher sees of a chat: its name, its queue count, its pane."""

    def __init__(self, name="bold-arch-1234-docs"):
        self.name = name
        self.delivered: list[str] = []
        self.notices: list[str] = []
        self.unattended = 0

    def deliver(self, text):
        self.delivered.append(text)
        # What the queue does with a `SESSION_INPUT` submission.
        self.unattended += 1

    def watcher(self):
        return SessionInboxWatcher(
            get_session_name=lambda: self.name,
            deliver=self.deliver,
            count_unattended=lambda: self.unattended,
            notify=self.notices.append,
        )


def _message(text):
    return SessionMessage(
        sender_key="calm-beam-1234",
        sender_name="calm-beam-1234-build",
        sender_cwd="/work/a",
        sent_at=time.time(),
        text=text,
    )


def _post(target, text):
    post_message(
        target,
        SessionMessage(
            sender_key="calm-beam-1234",
            sender_name="calm-beam-1234-build",
            sender_cwd="/work/a",
            sent_at=time.time(),
            text=text,
        ),
    )


def test_a_poll_publishes_a_live_record_for_the_open_conversation(folder):
    chat = _Chat()

    chat.watcher().poll()

    presence = find_presence("bold-arch-1234-docs")
    assert presence is not None
    assert presence.is_live()
    assert presence.name == "bold-arch-1234-docs"


def test_a_message_waiting_from_before_the_chat_started_is_delivered(folder):
    # Sent while this conversation was not open anywhere.
    _post("bold-arch-1234", "while you were away")
    chat = _Chat()

    chat.watcher().poll()

    assert len(chat.delivered) == 1
    assert chat.delivered[0].endswith("\nwhile you were away")
    assert '"calm-beam-1234-build"' in chat.delivered[0]
    assert count_pending("bold-arch-1234") == 0


def test_loading_another_conversation_ends_the_old_record_and_reads_the_new_inbox(
    folder,
):
    chat = _Chat("bold-arch-1234-docs")
    watcher = chat.watcher()
    watcher.poll()
    _post("calm-beam-5678", "for the other one")

    chat.name = "calm-beam-5678-notes"
    watcher.poll()

    assert find_presence("bold-arch-1234").ended_at is not None
    assert find_presence("calm-beam-5678").is_live()
    assert [t.split("\n", 1)[1] for t in chat.delivered] == ["for the other one"]


def test_past_the_limit_messages_wait_in_the_inbox_with_one_notice(folder, monkeypatch):
    monkeypatch.setenv("ZRB_LLM_SESSION_MESSAGE_MAX_CONSECUTIVE", "2")
    for i in range(4):
        _post("bold-arch-1234", f"ping {i}")
    chat = _Chat()
    watcher = chat.watcher()

    watcher.poll()
    watcher.poll()

    assert len(chat.delivered) == 2
    assert count_pending("bold-arch-1234") == 2
    assert len(chat.notices) == 1
    assert "2 more wait" in chat.notices[0]

    # The user writes: the queue's count goes back to zero.
    chat.unattended = 0
    watcher.poll()

    assert len(chat.delivered) == 4
    assert count_pending("bold-arch-1234") == 0


def test_zero_removes_the_limit(folder, monkeypatch):
    monkeypatch.setenv("ZRB_LLM_SESSION_MESSAGE_MAX_CONSECUTIVE", "0")
    for i in range(7):
        _post("bold-arch-1234", f"ping {i}")
    chat = _Chat()

    chat.watcher().poll()

    assert len(chat.delivered) == 7
    assert chat.notices == []


def test_turned_off_it_delivers_nothing_and_ends_its_record(folder, monkeypatch):
    chat = _Chat()
    watcher = chat.watcher()
    watcher.poll()
    _post("bold-arch-1234", "later")

    monkeypatch.setenv("ZRB_LLM_SESSION_MESSAGE_ENABLED", "off")
    watcher.poll()

    assert chat.delivered == []
    assert find_presence("bold-arch-1234").ended_at is not None
    assert count_pending("bold-arch-1234") == 1


def test_a_failing_poll_does_not_stop_the_loop_and_cancel_ends_the_record(
    folder, monkeypatch
):
    monkeypatch.setattr(inbox_watcher, "_MIN_POLL_SECONDS", 0.01)
    monkeypatch.setenv("ZRB_LLM_SESSION_MESSAGE_POLL_INTERVAL", "10")
    chat = _Chat()
    watcher = chat.watcher()
    calls = []
    real_poll = watcher.poll

    def flaky_poll():
        calls.append(1)
        if len(calls) == 1:
            raise OSError("disk full")
        real_poll()

    watcher.poll = flaky_poll

    async def run_briefly():
        task = asyncio.create_task(watcher.run())
        while len(calls) < 3:
            await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run_briefly())

    assert find_presence("bold-arch-1234").ended_at is not None


def test_ending_the_record_is_best_effort(folder, monkeypatch):
    chat = _Chat()
    watcher = chat.watcher()
    watcher.poll()

    def disk_full(*_args, **_kwargs):
        raise OSError("No space left on device")

    monkeypatch.setattr(inbox_watcher, "end_presence", disk_full)

    watcher.stop()  # does not raise


def test_opening_a_conversation_again_drops_its_forward(folder):
    from zrb.llm.capabilities.session_message.store import (
        forward_conversation,
        resolve_forward,
    )

    forward_conversation("bold-arch-1234-docs", "payment-refactor")
    _post("bold-arch-1234", "for the new name")

    _Chat("bold-arch-1234-docs").watcher().poll()  # `/load` of the old one

    assert resolve_forward("bold-arch-1234") == ("bold-arch-1234", "")


def test_a_held_reader_counts_messages_sent_to_a_forwarded_name(folder, monkeypatch):
    from zrb.llm.capabilities.session_message.store import forward_conversation

    monkeypatch.setenv("ZRB_LLM_SESSION_MESSAGE_MAX_CONSECUTIVE", "1")
    chat = _Chat("payment-refactor")
    chat.unattended = 1  # already at the limit
    from pathlib import Path

    from zrb.llm.capabilities.session_message.store import post_message

    old_inbox = Path(post_message("bold-arch-1234", _message("before"))).parent
    forward_conversation("bold-arch-1234-docs", "payment-refactor")
    # A sender that resolved the old name just before the forward was written.
    late = old_inbox / "99999999999999999999-late.json"
    late.write_text(json.dumps(_message("late").__dict__))

    chat.watcher().poll()

    assert chat.delivered == []
    assert len(chat.notices) == 1
    assert "2 more wait" in chat.notices[0]


def test_a_poll_waits_the_configured_interval(monkeypatch):
    monkeypatch.setenv("ZRB_LLM_SESSION_MESSAGE_POLL_INTERVAL", "7000")
    assert inbox_watcher.poll_seconds() == 7.0


@pytest.mark.parametrize("ms", ["0", "-1", "10"])
def test_a_poll_never_waits_less_than_the_floor(monkeypatch, ms):
    monkeypatch.setenv("ZRB_LLM_SESSION_MESSAGE_POLL_INTERVAL", ms)
    assert inbox_watcher.poll_seconds() == 0.5


def test_a_poll_never_waits_past_the_heartbeat(monkeypatch):
    monkeypatch.setenv("ZRB_LLM_SESSION_MESSAGE_POLL_INTERVAL", "120000")
    assert inbox_watcher.poll_seconds() == HEARTBEAT_SECONDS


def test_presence_stays_live_across_the_ttl_with_a_huge_interval(folder, monkeypatch):
    """A configured interval past the TTL must not show a running chat offline:
    polled at the waits the loop would use, the record is live throughout."""
    monkeypatch.setenv("ZRB_LLM_SESSION_MESSAGE_POLL_INTERVAL", "120000")
    clock = [1_000_000.0]
    monkeypatch.setattr(inbox_watcher.time, "time", lambda: clock[0])
    watcher = _Chat().watcher()
    start = clock[0]
    while clock[0] < start + 2 * PRESENCE_TTL_SECONDS:
        watcher.poll()
        presence = find_presence("bold-arch-1234-docs")
        assert presence.is_live(clock[0])
        clock[0] += inbox_watcher.poll_seconds()


def test_turned_off_at_the_start_the_loop_never_polls(folder, monkeypatch):
    monkeypatch.setenv("ZRB_LLM_SESSION_MESSAGE_ENABLED", "off")
    chat = _Chat()
    watcher = chat.watcher()
    polls = []
    watcher.poll = lambda: polls.append(1)

    asyncio.run(asyncio.wait_for(watcher.run(), timeout=1))

    assert polls == []
    assert find_presence("bold-arch-1234-docs") is None


def test_turned_off_while_running_the_loop_ends_its_record_and_stops(
    folder, monkeypatch
):
    monkeypatch.setattr(inbox_watcher, "_MIN_POLL_SECONDS", 0.01)
    monkeypatch.setenv("ZRB_LLM_SESSION_MESSAGE_POLL_INTERVAL", "10")
    chat = _Chat()
    watcher = chat.watcher()

    async def run_and_turn_off():
        task = asyncio.create_task(watcher.run())
        while find_presence("bold-arch-1234-docs") is None:
            await asyncio.sleep(0.01)
        monkeypatch.setenv("ZRB_LLM_SESSION_MESSAGE_ENABLED", "off")
        await asyncio.wait_for(task, timeout=1)  # ends by itself, no cancel

    asyncio.run(run_and_turn_off())

    assert find_presence("bold-arch-1234-docs").ended_at is not None
