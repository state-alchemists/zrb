"""`/save` moves a chat to a new conversation; messages for the old one follow.

The forward is the only change: the old name's waiting messages move to the
new inbox once each, later sends land there too, chains and cycles stop, and a
chat that has the old conversation open again reads its own inbox.
"""

import json
import os
import time
from pathlib import Path

import pytest

from zrb.llm.capabilities.session_message import store
from zrb.llm.capabilities.session_message.store import (
    MAX_FORWARD_HOPS,
    PRESENCE_RETAIN_SECONDS,
    SessionMessage,
    SessionPresence,
    count_pending,
    drop_forward,
    end_presence,
    forward_conversation,
    post_message,
    read_presences,
    resolve_forward,
    take_messages,
    write_presence,
)


@pytest.fixture
def folder(tmp_path, monkeypatch):
    monkeypatch.setenv("ZRB_LLM_SESSION_MESSAGE_DIR", str(tmp_path))
    return tmp_path


def _message(text):
    return SessionMessage("calm-beam-1234", "calm-beam-1234-x", "/w", time.time(), text)


def _texts(name):
    return [m.text for m in take_messages(name, limit=None)]


def _presence(key, *, pid, live=True):
    now = time.time()
    return SessionPresence(
        key=key,
        name=f"{key}-docs",
        cwd="/w",
        pid=pid,
        started_at=now,
        seen_at=now if live else now - 3600,
        ended_at=None if live else now - 3600,
    )


def test_waiting_messages_move_and_later_ones_follow(folder):
    post_message("bold-arch-1234", _message("before the save"))

    assert forward_conversation("bold-arch-1234-docs", "payment-refactor") == 1
    post_message("bold-arch-1234", _message("after the save"))

    assert count_pending("bold-arch-1234") == 0
    assert _texts("payment-refactor") == ["before the save", "after the save"]


def test_a_message_that_lands_in_the_old_inbox_late_is_still_collected(folder):
    old_inbox = Path(post_message("bold-arch-1234", _message("early"))).parent
    forward_conversation("bold-arch-1234", "payment-refactor")
    # A sender that resolved the old name just before the forward was written.
    (old_inbox / "99999999999999999999-late.json").write_text(
        json.dumps(_message("late").__dict__)
    )

    assert _texts("payment-refactor") == ["early", "late"]


def test_a_message_another_reader_claimed_first_is_not_moved_twice(folder, monkeypatch):
    post_message("bold-arch-1234", _message("contested"))
    real_rename = os.rename

    def lose_the_race(source, target):
        os.remove(source)  # the old inbox's reader took it first
        return real_rename(source, target)

    monkeypatch.setattr(os, "rename", lose_the_race)

    assert forward_conversation("bold-arch-1234", "payment-refactor") == 0
    monkeypatch.setattr(os, "rename", real_rename)
    assert _texts("payment-refactor") == []


def test_saving_under_the_same_key_forwards_nothing(folder):
    post_message("bold-arch-1234", _message("stays"))

    assert forward_conversation("bold-arch-1234", "bold-arch-1234-topic") == 0
    assert resolve_forward("bold-arch-1234") == ("bold-arch-1234", "")
    assert count_pending("bold-arch-1234") == 1


def test_a_chain_of_saves_is_followed_to_the_end(folder):
    forward_conversation("bold-arch-1234", "payment-refactor")
    forward_conversation("payment-refactor", "payment-v2")

    assert resolve_forward("bold-arch-1234") == ("payment-v2", "payment-v2")
    post_message("bold-arch-1234", _message("via two hops"))
    assert _texts("payment-v2") == ["via two hops"]


def test_a_cycle_stops_instead_of_looping(folder):
    forward_conversation("alpha", "beta")
    forward_conversation("beta", "alpha")

    key, _ = resolve_forward("alpha")

    assert key == "beta"
    post_message("alpha", _message("loop"))
    assert _texts("beta") == ["loop"]


def test_a_long_chain_is_cut_at_the_hop_limit(folder):
    names = [f"conv-{i}" for i in range(MAX_FORWARD_HOPS + 4)]
    for old, new in zip(names, names[1:]):
        forward_conversation(old, new)

    assert resolve_forward(names[0])[0] == names[MAX_FORWARD_HOPS]


def test_a_live_chat_on_the_old_key_beats_its_forward(folder):
    write_presence(_presence("bold-arch-1234", pid=os.getpid() + 1))
    post_message("bold-arch-1234", _message("for the open chat"))

    assert forward_conversation("bold-arch-1234", "payment-refactor") == 0

    assert resolve_forward("bold-arch-1234") == ("bold-arch-1234", "")
    assert _texts("payment-refactor") == []
    assert _texts("bold-arch-1234") == ["for the open chat"]


def test_the_forward_applies_once_the_other_chat_closes(folder):
    other = os.getpid() + 1
    write_presence(_presence("bold-arch-1234", pid=other))
    forward_conversation("bold-arch-1234", "payment-refactor")

    end_presence("bold-arch-1234", pid=other)
    post_message("bold-arch-1234", _message("after it closed"))

    assert _texts("payment-refactor") == ["after it closed"]


def test_dropping_the_forward_gives_the_old_name_its_inbox_back(folder):
    forward_conversation("bold-arch-1234", "payment-refactor")

    drop_forward("bold-arch-1234-docs")
    post_message("bold-arch-1234", _message("mine again"))

    assert _texts("bold-arch-1234") == ["mine again"]


def test_a_forward_past_retention_expires(folder, monkeypatch):
    forward_conversation("bold-arch-1234", "payment-refactor")
    later = time.time() + PRESENCE_RETAIN_SECONDS + 60
    monkeypatch.setattr(store.time, "time", lambda: later)

    assert resolve_forward("bold-arch-1234") == ("bold-arch-1234", "")
    assert list((folder / "forward").glob("*.json")) == []


def test_listing_shows_the_current_name_not_the_forwarded_one(folder):
    write_presence(_presence("bold-arch-1234", pid=1, live=False))
    write_presence(_presence("payment-refactor", pid=2))

    forward_conversation("bold-arch-1234", "payment-refactor")

    assert [p.key for p in read_presences()] == ["payment-refactor"]
