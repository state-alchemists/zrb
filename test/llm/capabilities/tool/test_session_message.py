"""The main agent's side: list the other sessions, and leave one a message that
names this session as its sender — never one the model chose."""

import asyncio
import time

import pytest

from zrb.llm.capabilities.permission import Capability, tool_capability
from zrb.llm.capabilities.session_message.store import (
    SessionPresence,
    take_messages,
    write_presence,
)
from zrb.llm.capabilities.tool.session_message import (
    create_list_sessions_tool,
    create_send_message_to_session_tool,
)
from zrb.llm.contracts.shared.ambient_state import set_current_tool_session


@pytest.fixture
def folder(tmp_path, monkeypatch):
    monkeypatch.setenv("ZRB_LLM_SESSION_MESSAGE_DIR", str(tmp_path))
    set_current_tool_session("calm-beam-1234-build")
    return tmp_path


def _record(key, name, *, live=True):
    now = time.time()
    write_presence(
        SessionPresence(
            key=key,
            name=name,
            cwd=f"/work/{key}",
            pid=1,
            started_at=now - 600,
            seen_at=now if live else now - 3600,
            ended_at=None if live else now - 3600,
        )
    )


def _send(session, message):
    tool = create_send_message_to_session_tool()
    return asyncio.run(tool(session=session, message=message, purpose="ask"))


def _list():
    return asyncio.run(create_list_sessions_tool()(purpose="look"))


def test_tools_carry_their_schema_names_and_a_meta_capability():
    send = create_send_message_to_session_tool()
    listing = create_list_sessions_tool()

    assert send.__name__ == "SendMessageToSession"
    assert listing.__name__ == "ListSessions"
    assert tool_capability(send) == Capability.META
    assert tool_capability(listing) == Capability.META


def test_listing_shows_other_sessions_live_and_offline_but_not_this_one(folder):
    _record("calm-beam-1234", "calm-beam-1234-build")
    _record("bold-arch-1234", "bold-arch-1234-docs")
    _record("wild-hall-7731", "wild-hall-7731-sweep", live=False)

    text = _list()

    assert "calm-beam-1234-build" not in text
    assert "bold-arch-1234-docs (live, in /work/bold-arch-1234" in text
    assert "wild-hall-7731-sweep (offline" in text


def test_listing_with_nobody_else_says_so(folder):
    _record("calm-beam-1234", "calm-beam-1234-build")

    assert "No other zrb chat session" in _list()


def test_a_message_names_this_session_as_its_sender(folder):
    _record("bold-arch-1234", "bold-arch-1234-docs")

    result = _send("bold-arch-1234-docs", "the build is green")

    assert "it is running" in result
    [message] = take_messages("bold-arch-1234", limit=10)
    assert message.sender_name == "calm-beam-1234-build"
    assert message.sender_key == "calm-beam-1234"
    assert message.text == "the build is green"


def test_a_message_to_an_offline_session_waits_for_it(folder):
    _record("wild-hall-7731", "wild-hall-7731-sweep", live=False)

    result = _send("wild-hall-7731", "when you are back")

    assert "not running" in result
    assert len(take_messages("wild-hall-7731", limit=10)) == 1


def test_a_session_never_seen_is_refused_with_the_known_names(folder):
    _record("bold-arch-1234", "bold-arch-1234-docs")

    result = _send("no-such-session", "hello")

    assert result.startswith("[SYSTEM SUGGESTION]")
    assert "bold-arch-1234-docs" in result
    assert take_messages("no-such-session", limit=10) == []


def test_this_session_and_an_empty_message_are_refused(folder):
    _record("calm-beam-1234", "calm-beam-1234-build")
    _record("bold-arch-1234", "bold-arch-1234-docs")

    assert _send("calm-beam-1234", "me?").startswith("[SYSTEM SUGGESTION]")
    assert _send("bold-arch-1234-docs", "  ").startswith("[SYSTEM SUGGESTION]")
    assert take_messages("bold-arch-1234", limit=10) == []


def test_a_message_to_a_saved_name_reaches_the_new_session_and_names_it(folder):
    from zrb.llm.capabilities.session_message.store import forward_conversation

    _record("bold-arch-1234", "bold-arch-1234-docs", live=False)
    _record("payment-refactor", "payment-refactor")
    forward_conversation("bold-arch-1234-docs", "payment-refactor")

    result = _send("bold-arch-1234-docs", "still there?")

    assert "payment-refactor" in result
    assert "was saved as payment-refactor" in result
    assert [m.text for m in take_messages("payment-refactor", limit=10)] == [
        "still there?"
    ]


def test_a_name_saved_as_this_session_is_refused(folder):
    from zrb.llm.capabilities.session_message.store import forward_conversation

    _record("bold-arch-1234", "bold-arch-1234-docs", live=False)
    forward_conversation("bold-arch-1234-docs", "calm-beam-1234-build")

    assert _send("bold-arch-1234-docs", "me?").startswith("[SYSTEM SUGGESTION]")
