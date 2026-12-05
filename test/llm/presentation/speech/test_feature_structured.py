"""A voice session that asks for the three-field reply, not a block to close.

The prompt names `spoken`, `body` and `emotion`; the Stop hook speaks the first
in the voice the third names; an empty `spoken` is silence, because there is no
marker for a model to forget.
"""

import logging
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from zrb.config.config import CFG
from zrb.llm.capabilities.hook.contracts.interface import HookContext
from zrb.llm.capabilities.hook.contracts.types import HookEvent
from zrb.llm.presentation.speech import SpeechConfig
from zrb.llm.presentation.speech.feature import SpeechSession, enable_speech


class FakeSpeaker:
    def __init__(self):
        self.said: list[str] = []
        self.voices: list[str] = []
        self.is_enabled = True

    def say(self, text, is_stale=None, voice="", cut_when_stale=True):
        self.said.append(text)
        self.voices.append(voice)

    def clear(self):
        pass

    def interrupt(self):
        pass

    def restart_backends(self):
        pass

    def close(self):
        pass


def _text_start(content: str):
    return SimpleNamespace(
        event_kind="part_start", part=SimpleNamespace(part_kind="text", content=content)
    )


def _text_delta(content: str):
    return SimpleNamespace(
        event_kind="part_delta",
        delta=SimpleNamespace(part_delta_kind="text", content_delta=content),
    )


def _tool_run():
    """A tool call the run is about to execute: it proves the response was kept."""
    return SimpleNamespace(event_kind="function_tool_call")


def _session(**config) -> SpeechSession:
    config.setdefault("enabled", True)
    config.setdefault("events", ["reply"])
    session = SpeechSession(SpeechConfig(**config).resolve())
    session.speaker = FakeSpeaker()  # type: ignore[assignment]
    return session


def _stop(
    message: str = "",
    spoken: str | None = None,
    emotion: str = "",
    spoken_from_body: bool = False,
) -> HookContext:
    event_data = {}
    if spoken is not None:
        event_data = {
            "spoken": spoken,
            "emotion": emotion,
            "spoken_from_body": spoken_from_body,
            "output": message,
        }
    return HookContext(
        event=HookEvent.STOP,
        event_data=event_data,
        last_assistant_message=message,
    )


def test_the_prompt_asks_for_the_three_fields_and_never_names_the_marker():
    session = _session()

    context = session.create_live_context()

    assert "`spoken`" in context
    assert "`body`" in context
    assert "`emotion`" in context
    assert "no marker" in context
    assert "<spoken>" not in context


@pytest.mark.asyncio
async def test_the_notice_after_a_miss_is_written_in_the_terms_of_the_fields():
    """The notice is appended to the same live context the prompt fills, so it
    has to speak the same shape: the reply is told to write `spoken`, not to
    open a marker the prompt no longer has. The payload here is the one the
    notice belongs to — a Stop carrying no voice fields at all."""
    session = _session()

    await session.handle_stop(
        _stop(
            message="Where things stand:\n\n| item | cost |\n| --- | --- |\n| a | 1 |"
        )
    )

    context = session.create_live_context()

    assert "did not end with a line for the ear" in context
    assert "`spoken`" in context
    assert "<spoken>" not in context


def test_enabling_speech_registers_a_getter_read_after_init(monkeypatch):
    """The built-in chat enables speech at import; `zrb_init.py` runs later and
    may still turn speech on, so the getter must read the live session when the
    agent is built, not when the feature was registered."""
    task = MagicMock()

    enable_speech(task)
    monkeypatch.setattr(CFG, "LLM_SPEECH_ENABLED", True)

    assert task.structured_speech_reply_getter() is True


def test_the_getter_stays_off_while_speech_is_off(monkeypatch):
    """Speech off keeps the ordinary text answer: the three fields are a voice
    mode, not a replacement for chat."""
    task = MagicMock()

    enable_speech(task)
    monkeypatch.setattr(CFG, "LLM_SPEECH_ENABLED", False)

    assert task.structured_speech_reply_getter() is False


@pytest.mark.asyncio
async def test_a_structured_reply_is_spoken_from_its_field():
    session = _session(emotion_voices={"happy": "alloy"})

    await session.handle_stop(_stop(spoken="The parser is fixed.", emotion="happy"))

    assert session.speaker.said == ["The parser is fixed."]
    assert session.speaker.voices == ["alloy"]
    assert "did not end with a line for the ear" not in session.create_live_context()


@pytest.mark.asyncio
async def test_an_empty_spoken_field_is_silence_not_a_missing_block():
    session = _session()

    await session.handle_stop(_stop(spoken=""))

    assert session.speaker.said == []
    assert "did not end with a line for the ear" not in session.create_live_context()


@pytest.mark.asyncio
async def test_a_reply_that_names_no_line_for_the_ear_is_written_down(caplog):
    """Silence the model asked for and a line it forgot read the same from here,
    and one that is never written down cannot be counted: this line is the
    denominator the ADR's miss rate needs."""
    session = _session()
    caplog.set_level(logging.INFO, logger="zrb.llm.presentation.speech.feature")

    await session.handle_stop(_stop(spoken="", message="Only the screen." * 10))

    assert session.speaker.said == []
    assert "named no line for the ear" in caplog.text
    assert "160 characters" in caplog.text


@pytest.mark.asyncio
async def test_a_structured_line_is_cut_at_the_length_the_voice_can_take():
    """`ZRB_LLM_SPEECH_CHUNK_MAX_CHARS` is the longest run one clip may hold, and
    the structured line is cut at it as the streamed reply is: a local engine
    drops words past its own token window, so a clip longer than the setting is
    words the listener never hears."""
    session = _session(stream=False, chunk_max_chars=30)

    await session.handle_stop(
        _stop(
            message="The parser is fixed and the suite is green.",
            spoken="The parser is fixed and the suite is green.",
        )
    )

    assert session.speaker.said == ["The parser is fixed and the", "suite is green."]


@pytest.mark.asyncio
async def test_speech_switched_off_before_stop_keeps_silence():
    """`/speech` can run while the reply is being written; the payload was
    built before the toggle, so the live speaker decides whether it is heard."""
    session = _session()
    session.speaker.is_enabled = False

    await session.handle_stop(_stop(spoken="The parser is fixed.", emotion="happy"))

    assert session.speaker.said == []


def test_progress_only_speech_keeps_the_text_answer():
    """A session that speaks tool progress but not replies has no listener for
    the spoken field, so the answer keeps the ordinary string shape."""
    task = MagicMock()

    enable_speech(task, SpeechConfig(enabled=True, events=["progress"]))

    assert task.structured_speech_reply_getter() is False


@pytest.mark.asyncio
async def test_a_structured_reply_is_said_a_sentence_at_a_time():
    """One queued line is one clip: it is made whole before its first word is
    heard, and captioned whole. Cut at the sentence ends, so the voice starts on
    the first sentence and the caption steps with it."""
    session = _session()

    await session.handle_stop(
        _stop(
            spoken="The parser is fixed and the suite is green. Two tests cover "
            "the change. Nothing else moved."
        )
    )

    assert session.speaker.said == [
        "The parser is fixed and the suite is green.",
        "Two tests cover the change.",
        "Nothing else moved.",
    ]


@pytest.mark.asyncio
async def test_a_prose_answer_is_read_once_as_its_opening():
    """A prose answer is not said while it streams: only its opening is the ear's,
    and the line is cut from the whole answer. The run says so with
    `spoken_from_body`, and the hook says it once."""
    session = _session(stream=True)

    session.handle_stream_event(_text_start(""))
    session.handle_stream_event(
        _text_delta("The parser is fixed and the suite is green. Two tests cover it.")
    )
    await session.handle_stop(
        _stop(
            message="The parser is fixed and the suite is green. Two tests cover it.",
            spoken="The parser is fixed and the suite is green.",
            spoken_from_body=True,
        )
    )

    assert session.speaker.said == ["The parser is fixed and the suite is green."]


@pytest.mark.asyncio
async def test_a_prose_answer_talked_over_is_not_read_at_stop():
    """A user who talked over the answer being written hears no more of it, even
    though the line is cut from the whole answer after the fact."""
    session = _session(stream=True)

    session.handle_stream_event(_text_start(""))
    session.handle_stream_event(
        _text_delta("The parser is fixed and the suite is green. ")
    )
    session.interrupt()

    await session.handle_stop(
        _stop(
            message="The parser is fixed and the suite is green.",
            spoken="The parser is fixed and the suite is green.",
            spoken_from_body=True,
        )
    )

    assert session.speaker.said == []


@pytest.mark.asyncio
async def test_the_line_of_a_call_is_said_after_a_preamble():
    """Words written before a tool call are heard while the model works. The
    answer's line arrives in the call's arguments, which never stream as text,
    so the hook still owes it."""
    session = _session(stream=True)

    session.handle_stream_event(_text_start("Let me check the build first. "))
    session.handle_stream_event(_tool_run())
    await session.handle_stop(_stop(spoken="The build is fixed.", emotion="happy"))

    assert session.speaker.said == [
        "Let me check the build first.",
        "The build is fixed.",
    ]


@pytest.mark.asyncio
async def test_silent_reply_logs_rendered_shown_length_not_call_json_wrapper(caplog):
    """`event_data['output']` holds the `final_result({...})` call; the miss-rate
    log measures `last_assistant_message`, which is what the screen showed."""
    session = _session()
    caplog.set_level(logging.INFO, logger="zrb.llm.presentation.speech.feature")

    context = HookContext(
        event=HookEvent.STOP,
        event_data={
            "spoken": "",
            "emotion": "",
            "spoken_from_body": False,
            "output": 'final_result({"spoken": "", "body": "", "emotion": ""})',
        },
        last_assistant_message="",
    )
    await session.handle_stop(context)

    assert "0 characters are shown" in caplog.text
