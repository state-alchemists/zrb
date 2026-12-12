"""The page's text box as a chat feature: which transport it follows, and what a line becomes.

The reader itself -- one long GET, reconnected, blank lines dropped -- is tested beside this in
`test_remote_typed.py`, with the fake responses it needs. Here the transport is the fake, and what
is being tested is the trigger: that it reads a page's box whether or not any voice is named, that
it follows the transport while the chat runs, and that a line it hands on is the user's own words,
typed rather than said.
"""

import asyncio
import contextlib

from zrb.config.config import CFG
from zrb.llm.contracts.shared.input_source import WEB_INPUT
from zrb.llm.presentation import face_server_transport, page_transport
from zrb.llm.presentation.typed import feature
from zrb.llm.presentation.typed.feature import enable_typed_input

REMOTE_URL = "http://127.0.0.1:7777"


class FakeChat:
    """A chat task with the two registration methods `replace_registration` uses."""

    def __init__(self):
        self.triggers = []

    def append_trigger(self, item):
        self.triggers.append(item)

    def remove_trigger(self, item):
        self.triggers.remove(item)


def _looks_often(monkeypatch, seconds=0.01):
    """Look at the transport often enough for a test to see it move."""
    monkeypatch.setattr(feature, "RECHECK_SECONDS", seconds)


class Box:
    """A page's text box: the lines written into it, then silence until let go."""

    made: "list[Box]" = []

    def __init__(self, *args, **kwargs):
        self.closed = False
        self.written: "asyncio.Queue[str]" = asyncio.Queue()
        Box.made.append(self)

    async def lines(self):
        try:
            while True:
                yield await self.written.get()
        finally:
            self.closed = True


class NoBox:
    """A page that serves a box route which ends at once, as a 404 does."""

    made = 0

    def __init__(self, *args, **kwargs):
        NoBox.made += 1

    async def lines(self):
        return
        yield ""


class FakeTransport:
    """A page of a project's own: a text box, and no reader unless it has one."""

    is_local = False
    made: "list[FakeTransport]" = []

    def __init__(self, box=Box):
        self._box = box
        self.opened = 0
        FakeTransport.made.append(self)

    def open_typed(self):
        self.opened += 1
        return None if self._box is None else self._box()


def _chat():
    chat = FakeChat()
    enable_typed_input(chat)
    return chat


def _look_at(trigger, seconds=0.05):
    """Ask *trigger* for a line, and give it *seconds* to deliver one."""

    async def look():
        waiting = asyncio.ensure_future(trigger.__anext__())
        await asyncio.sleep(seconds)
        delivered = waiting.done()
        if not delivered:
            waiting.cancel()
        with contextlib.suppress(BaseException):
            await waiting
        await trigger.aclose()
        return delivered

    return asyncio.run(look())


def test_with_no_page_nothing_is_read(monkeypatch):
    """No transport, no text box: a box belongs to a page, and there is none."""
    monkeypatch.delenv(f"{CFG.ENV_PREFIX}_LLM_FACE_SERVER_URL", raising=False)
    _looks_often(monkeypatch)
    Box.made = []
    chat = _chat()

    assert not _look_at(chat.triggers[0]())
    assert Box.made == [], "a box was opened with no page named"


def test_a_page_with_a_keyboard_and_no_voice_is_read(monkeypatch):
    """A text box needs no microphone. Nothing here waits for a voice to be
    named before a line typed on the page reaches the chat."""
    monkeypatch.delenv(f"{CFG.ENV_PREFIX}_LLM_FACE_SERVER_URL", raising=False)
    _looks_often(monkeypatch)
    Box.made = []
    page_transport.use_page_transport(FakeTransport())
    chat = _chat()

    async def type_a_line():
        waiting = asyncio.ensure_future(chat.triggers[0]().__anext__())
        while not Box.made:
            await asyncio.sleep(0.01)
        Box.made[0].written.put_nowait("typed with no microphone anywhere")
        return await waiting

    item = asyncio.run(type_a_line())

    assert item.text == "typed with no microphone anywhere"
    assert item.source is WEB_INPUT


def test_the_box_opens_when_the_setting_arrives_after_the_chat_started(monkeypatch):
    """`/set LLM_FACE_SERVER_URL ...` moves the speaker and the microphone without a
    restart, and a box that only read the setting once left typing behind."""
    monkeypatch.delenv(f"{CFG.ENV_PREFIX}_LLM_FACE_SERVER_URL", raising=False)
    _looks_often(monkeypatch)
    Box.made = []
    monkeypatch.setattr(face_server_transport, "RemoteTyped", Box)
    chat = _chat()

    async def type_after_setting():
        waiting = asyncio.ensure_future(chat.triggers[0]().__anext__())
        await asyncio.sleep(0.05)
        assert Box.made == [], "a box was opened before any server was named"
        monkeypatch.setenv(f"{CFG.ENV_PREFIX}_LLM_FACE_SERVER_URL", REMOTE_URL)
        while not Box.made:
            await asyncio.sleep(0.01)
        Box.made[0].written.put_nowait("typed after the setting moved")
        return await waiting

    item = asyncio.run(type_after_setting())

    assert item.text == "typed after the setting moved"
    assert item.source is WEB_INPUT


def test_the_box_follows_the_transport_to_another_page(monkeypatch):
    """One box at a time: the reader for the page that was current is let go
    before the one for the current page is opened, or two readers would split a
    message."""
    monkeypatch.delenv(f"{CFG.ENV_PREFIX}_LLM_FACE_SERVER_URL", raising=False)
    _looks_often(monkeypatch)
    Box.made = []
    page_transport.use_page_transport(FakeTransport())
    chat = _chat()

    async def move_the_voice():
        trigger = chat.triggers[0]()
        waiting = asyncio.ensure_future(trigger.__anext__())
        while not Box.made:
            await asyncio.sleep(0.01)
        Box.made[0].written.put_nowait("from the first page")
        before = await waiting
        waiting = asyncio.ensure_future(trigger.__anext__())
        page_transport.use_page_transport(FakeTransport())
        while len(Box.made) < 2:
            await asyncio.sleep(0.01)
        Box.made[1].written.put_nowait("from the second page")
        after = await waiting
        await trigger.aclose()
        return before, after

    before, after = asyncio.run(move_the_voice())

    assert Box.made[0].closed, "the box for the page that was current is still open"
    assert (before.text, after.text) == ("from the first page", "from the second page")


def test_a_page_whose_box_route_ends_is_not_asked_again(monkeypatch):
    """A reader that ends has said the page has no such route; asking a second later
    would get the same answer, so the transport is waited on instead."""
    monkeypatch.delenv(f"{CFG.ENV_PREFIX}_LLM_FACE_SERVER_URL", raising=False)
    _looks_often(monkeypatch)
    NoBox.made = 0
    page_transport.use_page_transport(FakeTransport(box=NoBox))
    chat = _chat()

    assert not _look_at(chat.triggers[0](), seconds=0.1)
    assert NoBox.made == 1, f"a page with no box was asked {NoBox.made} times"


def test_a_transport_with_no_text_box_is_not_asked_again(monkeypatch):
    """A page that has no box says so once. A box is not a fault to retry."""
    monkeypatch.delenv(f"{CFG.ENV_PREFIX}_LLM_FACE_SERVER_URL", raising=False)
    _looks_often(monkeypatch)
    transport = FakeTransport(box=None)
    page_transport.use_page_transport(transport)
    chat = _chat()

    assert not _look_at(chat.triggers[0](), seconds=0.1)
    assert transport.opened == 1, "a page with no box was asked again"


def test_letting_the_trigger_go_closes_the_box(monkeypatch):
    monkeypatch.delenv(f"{CFG.ENV_PREFIX}_LLM_FACE_SERVER_URL", raising=False)
    _looks_often(monkeypatch)
    Box.made = []
    page_transport.use_page_transport(FakeTransport())
    chat = _chat()

    assert not _look_at(chat.triggers[0](), seconds=0.05)
    assert Box.made[0].closed, "the box outlived the trigger that opened it"


def test_a_typed_line_becomes_a_turn_of_its_own(monkeypatch):
    """Provenance is the web's, because it was typed rather than said: the turn
    says where it came from without being presented as transcription."""

    class Reader:
        async def lines(self):
            yield "typed on the phone"

    monkeypatch.delenv(f"{CFG.ENV_PREFIX}_LLM_FACE_SERVER_URL", raising=False)
    _looks_often(monkeypatch)
    page_transport.use_page_transport(FakeTransport(box=Reader))
    chat = _chat()

    async def collect():
        return await chat.triggers[0]().__anext__()

    item = asyncio.run(collect())

    assert item.text == "typed on the phone"
    assert item.source is WEB_INPUT
