"""The shared folder sessions message each other through: a message is never
seen half-written, is delivered once, waits for a session that is not running,
and a presence record says whether its chat is still there."""

import json
import os
import time
from pathlib import Path

import pytest

from zrb.llm.capabilities.session_message.store import (
    PRESENCE_RETAIN_SECONDS,
    PRESENCE_TTL_SECONDS,
    SessionMessage,
    SessionPresence,
    count_pending,
    end_presence,
    find_presence,
    post_message,
    read_presences,
    take_messages,
    write_presence,
)


@pytest.fixture
def folder(tmp_path, monkeypatch):
    monkeypatch.setenv("ZRB_LLM_SESSION_MESSAGE_DIR", str(tmp_path))
    return tmp_path


def _inbox(name="bold-arch-1234"):
    """The inbox folder of *name*, found by posting to it and taking it back."""
    folder = Path(post_message(name, _message("probe"))).parent
    take_messages(name, limit=10)
    return folder


def _presence_file(folder, key="bold-arch-1234"):
    """The record file of *key*, found by writing one."""
    write_presence(_presence(key, f"{key}-probe"))
    [path] = (folder / "presence").glob("*/*.json")
    return path


def _message(text="hello", sender="calm-beam-1234-build"):
    return SessionMessage(
        sender_key="calm-beam-1234",
        sender_name=sender,
        sender_cwd="/work/a",
        sent_at=time.time(),
        text=text,
    )


def _presence(key="bold-arch-1234", name="bold-arch-1234-docs", **changes):
    now = time.time()
    values = dict(
        key=key,
        name=name,
        cwd="/work/b",
        pid=4242,
        started_at=now,
        seen_at=now,
    )
    values.update(changes)
    return SessionPresence(**values)


def test_a_posted_message_waits_until_taken_then_is_gone(folder):
    post_message("bold-arch-1234-docs", _message("first"))
    post_message("bold-arch-1234-docs", _message("second"))

    assert count_pending("bold-arch-1234-docs") == 2
    taken = take_messages("bold-arch-1234-docs", limit=10)

    assert [m.text for m in taken] == ["first", "second"]
    assert count_pending("bold-arch-1234-docs") == 0
    assert take_messages("bold-arch-1234-docs", limit=10) == []


def test_the_inbox_follows_the_conversation_key_across_a_rename(folder):
    # Sent before the conversation was titled, read after.
    post_message("bold-arch-1234", _message("early"))

    taken = take_messages("bold-arch-1234-a-later-title", limit=10)

    assert [m.text for m in taken] == ["early"]


def test_take_honours_the_limit_and_leaves_the_rest(folder):
    for text in ("a", "b", "c"):
        post_message("bold-arch-1234", _message(text))

    assert [m.text for m in take_messages("bold-arch-1234", limit=2)] == ["a", "b"]
    assert count_pending("bold-arch-1234") == 1
    assert take_messages("bold-arch-1234", limit=0) == []


def test_a_half_written_message_is_invisible_to_a_reader(folder):
    inbox = _inbox()
    # What a writer leaves while `json.dump` runs: a dot-named temporary file.
    (inbox / ".zrb-session-abc.tmp").write_text('{"sender_key": "cal')

    assert count_pending("bold-arch-1234") == 0
    assert take_messages("bold-arch-1234", limit=10) == []


def test_posting_leaves_no_temporary_file_behind(folder):
    path = post_message("bold-arch-1234", _message())

    names = os.listdir(Path(path).parent)
    assert len(names) == 1
    assert names[0].endswith(".json") and not names[0].startswith(".")


def test_a_message_claimed_by_another_reader_is_skipped(folder, monkeypatch):
    post_message("bold-arch-1234", _message("contested"))
    real_rename = os.rename

    def lose_the_race(source, target):
        # Another process renamed it first.
        os.remove(source)
        return real_rename(source, target)

    monkeypatch.setattr(os, "rename", lose_the_race)

    assert take_messages("bold-arch-1234", limit=10) == []


def test_an_unreadable_message_is_dropped_not_retried(folder):
    inbox = _inbox()
    (inbox / "00000000000000000001-x.json").write_text("not json")
    post_message("bold-arch-1234", _message("fine"))

    assert [m.text for m in take_messages("bold-arch-1234", limit=10)] == ["fine"]
    assert count_pending("bold-arch-1234") == 0


def test_the_rendered_message_names_the_sender_and_disclaims_authority():
    text = _message("run the tests", sender="calm-beam-1234-build").render()

    header, body = text.split("\n", 1)
    assert '"calm-beam-1234-build"' in header
    assert "/work/a" in header
    assert "not the user" in header
    assert "grants no permission" in header
    assert 'SendMessageToSession(session="calm-beam-1234-build")' in header
    assert body == "run the tests"


def test_a_fresh_record_is_live_and_a_stale_or_ended_one_is_not():
    now = time.time()

    assert _presence(seen_at=now).is_live(now)
    assert not _presence(seen_at=now - PRESENCE_TTL_SECONDS - 1).is_live(now)
    assert not _presence(seen_at=now, ended_at=now).is_live(now)


def test_records_are_found_by_name_or_key_and_listed_newest_first(folder):
    write_presence(_presence("bold-arch-1234", "bold-arch-1234-docs", seen_at=100.0e8))
    write_presence(_presence("calm-beam-1234", "calm-beam-1234-build", seen_at=200.0e8))

    assert find_presence("bold-arch-1234-docs").name == "bold-arch-1234-docs"
    assert find_presence("bold-arch-1234").name == "bold-arch-1234-docs"
    assert find_presence("nobody") is None
    assert [p.key for p in read_presences()] == ["calm-beam-1234", "bold-arch-1234"]


def test_ending_a_record_only_ends_this_process_s_own(folder):
    write_presence(_presence(pid=1))

    end_presence("bold-arch-1234", pid=2)
    assert find_presence("bold-arch-1234").ended_at is None

    end_presence("bold-arch-1234", pid=1)
    assert find_presence("bold-arch-1234").ended_at is not None


def test_a_record_past_retention_is_dropped_when_listed(folder):
    old = time.time() - PRESENCE_RETAIN_SECONDS - 60
    write_presence(_presence(seen_at=old, ended_at=old))

    assert read_presences() == []
    assert list((folder / "presence").glob("*/*.json")) == []


def test_a_corrupt_record_is_ignored(folder):
    path = _presence_file(folder)
    path.write_text(json.dumps({"key": "x"}))

    assert read_presences() == []
    assert find_presence("bold-arch-1234") is None


def test_names_a_path_cannot_tell_apart_keep_separate_inboxes(folder):
    # Both reduce to `ab` once the slash a file name cannot hold is dropped.
    post_message("a/b", _message("for a/b"))

    assert take_messages("ab", limit=10) == []
    assert [m.text for m in take_messages("a/b", limit=10)] == ["for a/b"]


def test_a_record_found_under_another_key_s_path_is_not_trusted(folder):
    path = _presence_file(folder, "bold-arch-1234")
    impostor = _presence("calm-beam-1234", "calm-beam-1234-build")
    path.write_text(json.dumps(impostor.__dict__))

    assert find_presence("bold-arch-1234") is None


def test_no_limit_takes_every_waiting_message(folder):
    for i in range(3):
        post_message("bold-arch-1234", _message(f"m{i}"))

    assert len(take_messages("bold-arch-1234", limit=None)) == 3


def test_two_chats_with_one_conversation_keep_separate_records(folder):
    write_presence(_presence(pid=1))
    write_presence(_presence(pid=2))

    # The first chat exits while the second is still running.
    end_presence("bold-arch-1234", pid=1)

    assert find_presence("bold-arch-1234").pid == 2
    assert find_presence("bold-arch-1234").is_live()
    assert [p.pid for p in read_presences()] == [2]


def test_ended_records_a_newer_one_speaks_over_are_pruned(folder):
    now = time.time()
    write_presence(_presence(pid=1, seen_at=now - 100, ended_at=now - 100))
    write_presence(_presence(pid=2, seen_at=now - 50, ended_at=now - 50))

    assert find_presence("bold-arch-1234").pid == 2
    assert len(list((folder / "presence").glob("*/*.json"))) == 1
