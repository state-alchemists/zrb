"""A voice session that asks for the three-field reply, not a block to close.

The prompt names `spoken`, `body` and `emotion`; the Stop hook speaks the first
in the voice the third names; an empty `spoken` is silence, because there is no
marker for a model to forget.
"""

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


def _session(**config) -> SpeechSession:
    config.setdefault("enabled", True)
    config.setdefault("events", ["reply"])
    session = SpeechSession(SpeechConfig(**config).resolve())
    session.speaker = FakeSpeaker()  # type: ignore[assignment]
    return session


def _stop(
    message: str = "", spoken: str | None = None, emotion: str = ""
) -> HookContext:
    event_data = {}
    if spoken is not None:
        event_data = {"spoken": spoken, "emotion": emotion}
    return HookContext(
        event=HookEvent.STOP,
        event_data=event_data,
        last_assistant_message=message,
    )


def test_the_prompt_asks_for_the_three_fields_instead_of_a_marker():
    session = _session()

    context = session.create_live_context()

    assert "`spoken`" in context
    assert "`body`" in context
    assert "`emotion`" in context
    assert "There is no marker" in context
    assert "Never write `<spoken>`" in context
    assert "no `<spoken>` block" not in context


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
    assert "no `<spoken>` block" not in session.create_live_context()


@pytest.mark.asyncio
async def test_an_empty_spoken_field_is_silence_not_a_missing_block():
    session = _session()

    await session.handle_stop(_stop(spoken=""))

    assert session.speaker.said == []
    assert "no `<spoken>` block" not in session.create_live_context()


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
