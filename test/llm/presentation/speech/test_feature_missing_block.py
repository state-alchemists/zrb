"""A reply that did not end with a line for the ear, and the notice that says so.

Nothing else observes the reply, so a miss would be silent both ways: the
listener hears the whole reply — table, code, paths — and the writer is never
told. These pin the check and the notice it carries to the next turn, which is
written in the terms of the three fields because that is the shape the next
turn answers in.
"""

import pytest

from zrb.llm.capabilities.hook.contracts.interface import HookContext
from zrb.llm.capabilities.hook.contracts.types import HookEvent
from zrb.llm.presentation.speech import SpeechConfig
from zrb.llm.presentation.speech.feature import SpeechSession


class FakeSpeaker:
    def __init__(self):
        self.said: list[str] = []
        self.is_enabled = True

    def say(self, text, is_stale=None, voice="", cut_when_stale=True):
        self.said.append(text)

    def clear(self):
        pass

    def interrupt(self):
        pass

    def restart_backends(self):
        pass

    def close(self):
        pass


def _session(**config) -> SpeechSession:
    config.setdefault("enabled", True)
    config.setdefault("events", ["reply"])
    session = SpeechSession(SpeechConfig(**config).resolve())
    session.speaker = FakeSpeaker()  # type: ignore[assignment]
    return session


def _stop(message: str, nested: bool = False, **event_data: object) -> HookContext:
    data: dict = {"nested_run": True} if nested else {}
    data.update(event_data)
    return HookContext(
        event=HookEvent.STOP,
        event_data=data,
        last_assistant_message=message,
    )


@pytest.mark.asyncio
async def test_a_reply_that_wanted_a_block_is_told_about_it_next_turn(caplog):
    """The reply is already heard by the time it can be noticed, so the notice
    is carried to the next turn — which is when the model can still do
    something with it — and the log says so for whoever reads the log."""
    session = _session()

    await session.handle_stop(
        _stop("Where things stand:\n\n| item | cost |\n| --- | --- |\n| a | 1 |")
    )

    assert "did not end with a line for the ear" in session.create_live_context()
    assert any(
        "did not end with a line for the ear" in r.getMessage() for r in caplog.records
    )


@pytest.mark.asyncio
async def test_a_reply_that_answers_in_text_is_told_to_call_the_tool(caplog):
    """The run takes a string where the shape was asked for, cuts a line from
    it, and records that in `spoken_from_body` — so the hook knows how the reply
    arrived without reading it, and names the call and its two parameters."""
    session = _session()

    await session.handle_stop(
        _stop(
            "The parser is fixed and the suite is green. " + "Detail. " * 40,
            spoken="The parser is fixed and the suite is green.",
            spoken_from_body=True,
            output="The parser is fixed and the suite is green. " + "Detail. " * 40,
            emotion="",
        )
    )

    context = session.create_live_context()
    assert "answered in text" in context
    assert "`spoken`" in context
    assert "did not end with a line for the ear" not in context
    assert any("came back as text" in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_a_short_text_answer_is_told_too():
    """Nothing about the miss depends on length: a one-line answer came back as
    text just the same, so the short-reply exemption must not leave it without
    a word."""
    session = _session()

    await session.handle_stop(
        _stop(
            "Done.",
            spoken="Done.",
            spoken_from_body=True,
            output="Done.",
            emotion="",
        )
    )

    assert "answered in text" in session.create_live_context()


@pytest.mark.asyncio
async def test_a_call_whose_body_names_the_tag_is_not_told_to_call_it():
    """The call was made: its body merely talks about the tag. Nothing in the
    payload says the answer arrived as text, so the notice stays away — reading
    the rendered body would turn an example into a fault."""
    session = _session()
    shown = "Here is the shape:\n\n<final_result>\nDone.\n</final_result>"

    await session.handle_stop(
        _stop(
            shown,
            spoken="Here is the shape.",
            spoken_from_body=False,
            output='final_result({"spoken": "Here is the shape.", ...})',
            emotion="",
        )
    )

    context = session.create_live_context()
    assert "answered in text" not in context
    assert "did not end with a line for the ear" not in context


@pytest.mark.asyncio
async def test_a_reply_that_quotes_the_tag_is_told_about_the_line_only():
    """A long reply that names the tag in code came back with no voice fields at
    all, so the notice stays the one about the missing line."""
    session = _session()

    await session.handle_stop(
        _stop("A long enough answer. " * 20 + "\n\nThe tool is `<final_result>`.")
    )

    context = session.create_live_context()
    assert "did not end with a line for the ear" in context
    assert "answered in text" not in context


@pytest.mark.asyncio
async def test_a_text_answer_with_no_line_at_all_is_told_too():
    """A reply that is all table or code leaves the run with no line to cut, so
    `spoken` is `None` and the hook takes the prose branch rather than the
    structured one. The miss is still the call, not the block."""
    session = _session()

    await session.handle_stop(
        _stop(
            "| item | cost |\n| --- | --- |\n| a | 1 |",
            spoken=None,
            spoken_from_body=True,
        )
    )

    context = session.create_live_context()
    assert "answered in text" in context
    assert "did not end with a line for the ear" not in context


@pytest.mark.asyncio
async def test_a_structured_reply_that_quotes_the_tag_is_not_told_off():
    """A reply talking about the tool names the tag in code; it is not the
    fault, and a notice here would send it chasing one it did not commit."""
    session = _session()
    shown = "Name it ``<final_result>`` when you write about the call."

    await session.handle_stop(
        _stop(shown, spoken="Call the tool, not the tag.", output=shown)
    )

    assert "answered in text" not in session.create_live_context()


@pytest.mark.asyncio
async def test_a_reply_that_leaves_its_block_open_is_told_about_it_next_turn():
    """A block left open is read as the rest of the reply too, so the detail the
    block was for reaches the ear — the miss a block exists to stop."""
    session = _session()

    await session.handle_stop(
        _stop("<spoken>The parser is fixed.\n\nThe detail nobody wants read out.")
    )

    assert "did not end with a line for the ear" in session.create_live_context()


@pytest.mark.asyncio
async def test_a_reply_that_marked_a_block_is_not_told_off():
    """The block is what the rule asks for, so a reply carrying one is
    finished, however much eye-only material sits outside it."""
    session = _session()

    await session.handle_stop(
        _stop("<spoken>Done.</spoken>\n\n| item | cost |\n| --- | --- |\n| a | 1 |")
    )

    assert "did not end with a line for the ear" not in session.create_live_context()


@pytest.mark.asyncio
async def test_the_notice_goes_when_the_next_reply_marks_a_block():
    session = _session()
    await session.handle_stop(_stop("A long enough answer. " * 20))
    assert "did not end with a line for the ear" in session.create_live_context()

    await session.handle_stop(_stop("<spoken>Done.</spoken>"))

    assert "did not end with a line for the ear" not in session.create_live_context()


@pytest.mark.asyncio
async def test_a_short_reply_without_a_block_is_left_alone():
    """A short answer needs no block, so the check must not nag about one."""
    session = _session()

    await session.handle_stop(_stop("Yes."))

    assert "did not end with a line for the ear" not in session.create_live_context()


@pytest.mark.asyncio
async def test_a_streamed_reply_that_claimed_the_turn_is_still_checked():
    """A streamed reply is spoken as it arrives and never reaches `say_reply`,
    so a check put there would have missed every one of them."""
    session = _session(stream=True)

    await session.handle_stop(_stop("A long enough answer. " * 20))

    assert "did not end with a line for the ear" in session.create_live_context()


@pytest.mark.asyncio
async def test_a_subagents_reply_is_not_the_users_and_is_not_checked():
    """Only the turn the user is in is theirs; a delegated run's words were
    never meant for the ear."""
    session = _session()

    await session.handle_stop(_stop("A long enough answer. " * 20, nested=True))

    assert "did not end with a line for the ear" not in session.create_live_context()


@pytest.mark.asyncio
async def test_the_notice_claims_nothing_about_what_was_heard():
    """The reply may be repaired, cut short by a barge-in, or muted between
    being written and being listened to, so the notice states the omission and
    the rule and stops there."""
    session = _session()

    await session.handle_stop(_stop("A long enough answer. " * 20))

    context = session.create_live_context()
    assert "did not end with a line for the ear" in context
    assert "whole reply" not in context
    assert "summary" not in context
    assert "repaired" not in context


@pytest.mark.asyncio
async def test_a_reply_while_speech_is_off_is_not_noticed():
    """Nobody heard it, so there is nothing to tell the model about it."""
    session = _session()
    session.speaker.is_enabled = False

    await session.handle_stop(_stop("A long enough answer. " * 20))

    session.speaker.is_enabled = True
    assert "answered in text" not in session.create_live_context()


@pytest.mark.asyncio
async def test_turning_speech_off_forgets_a_notice_already_standing():
    session = _session()
    await session.handle_stop(_stop("A long enough answer. " * 20))
    assert "did not end with a line for the ear" in session.create_live_context()

    session.toggle({}, None)
    session.toggle({}, None)

    assert "did not end with a line for the ear" not in session.create_live_context()


@pytest.mark.asyncio
async def test_a_turn_that_says_nothing_replaces_the_note():
    """The notice is about the last reply. A turn with no reply at all leaves
    nothing for it to be about, so an older miss does not carry over."""
    session = _session()
    await session.handle_stop(_stop("A long enough answer. " * 20))
    assert "did not end with a line for the ear" in session.create_live_context()

    await session.handle_stop(_stop(""))

    assert "did not end with a line for the ear" not in session.create_live_context()


@pytest.mark.asyncio
async def test_the_notice_can_be_switched_off():
    """The notice costs the next request a line, so a session that does not
    want it must not carry it — and must not log a miss either."""
    session = _session(block_notice_enabled=False)

    await session.handle_stop(_stop("A long enough answer. " * 20))

    assert "did not end with a line for the ear" not in session.create_live_context()


@pytest.mark.asyncio
async def test_the_notice_is_on_by_default_and_the_knob_reads_cfg(monkeypatch, caplog):
    monkeypatch.setenv("ZRB_LLM_SPEECH_BLOCK_NOTICE_ENABLED", "false")
    session = _session()

    await session.handle_stop(_stop("A long enough answer. " * 20))

    assert "did not end with a line for the ear" not in session.create_live_context()
    assert "answered in text" not in session.create_live_context()
    assert not any(
        "did not end with a line for the ear" in r.getMessage() for r in caplog.records
    )
    assert not any("came back as text" in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_a_cancelled_turn_replaces_the_note():
    """Esc ends the turn without a finished reply — the same case as the empty
    turn, reached through the hook's `reason`."""
    session = _session()
    await session.handle_stop(_stop("A long enough answer. " * 20))
    assert "did not end with a line for the ear" in session.create_live_context()

    await session.handle_stop(
        HookContext(
            event=HookEvent.STOP,
            event_data={"reason": "escape"},
            last_assistant_message="A long enough answer. " * 20,
        )
    )

    assert "did not end with a line for the ear" not in session.create_live_context()


@pytest.mark.asyncio
async def test_a_line_the_model_wrote_is_not_told_about():
    """The shape was answered, so there is no miss to report."""
    session = _session()

    await session.handle_stop(
        _stop(
            "The parser is fixed.",
            spoken="The parser is fixed.",
            spoken_from_body=False,
            output="The parser is fixed.",
            emotion="",
        )
    )

    context = session.create_live_context()
    assert "answered in text" not in context
    assert "did not end with a line for the ear" not in context


@pytest.mark.asyncio
async def test_a_cut_line_is_not_noticed_when_the_notice_is_switched_off(caplog):
    session = _session(block_notice_enabled=False)

    await session.handle_stop(
        _stop(
            "The parser is fixed.",
            spoken="The parser is fixed.",
            spoken_from_body=True,
            output="The parser is fixed.",
        )
    )

    assert "did not end with a line for the ear" not in session.create_live_context()
    assert "answered in text" not in session.create_live_context()
    assert not any(
        "did not end with a line for the ear" in r.getMessage() for r in caplog.records
    )
    assert not any("came back as text" in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_a_cut_line_while_speech_is_off_is_not_noticed():
    """Nobody heard it, so there is nothing to tell the model about it."""
    session = _session()
    session.speaker.is_enabled = False

    await session.handle_stop(
        _stop(
            "The parser is fixed.",
            spoken="The parser is fixed.",
            spoken_from_body=True,
            output="The parser is fixed.",
        )
    )

    session.speaker.is_enabled = True
    assert "answered in text" not in session.create_live_context()
