"""A voice session that asks for a structured reply, not a block it must close.

The prompt names the two fields, the rendered block is what the Stop hook
reads, and an empty `spoken` field is silence — the same contract the tag mode
has, with the marker owned by the harness instead of the model.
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


def _stop(message: str) -> HookContext:
    return HookContext(
        event=HookEvent.STOP,
        event_data={},
        last_assistant_message=message,
    )


def test_the_prompt_asks_for_the_two_fields_instead_of_a_marker(monkeypatch):
    monkeypatch.setenv("ZRB_LLM_SPEECH_STRUCTURED_REPLY", "true")
    session = _session()

    context = session.create_live_context()

    assert "`spoken`" in context
    assert "`body`" in context
    assert "Never write `<spoken>`" in context
    assert "no `<spoken>` block" not in context


def test_the_setting_is_off_by_default(monkeypatch):
    monkeypatch.delenv("ZRB_LLM_SPEECH_STRUCTURED_REPLY", raising=False)

    assert not CFG.LLM_SPEECH_STRUCTURED_REPLY


def test_enabling_speech_registers_a_getter_read_after_init(monkeypatch):
    """The built-in chat enables speech at import; `zrb_init.py` runs later and
    may still set the option, so the getter must read the config when the agent
    is built, not when the feature was registered."""
    task = MagicMock()

    enable_speech(task)
    monkeypatch.setattr(CFG, "LLM_SPEECH_ENABLED", True)
    monkeypatch.setattr(CFG, "LLM_SPEECH_STRUCTURED_REPLY", True)

    assert task.structured_speech_reply_getter() is True


def test_the_getter_stays_off_while_speech_is_off(monkeypatch):
    """The setting is a mode of speech, not a replacement for it: with speech
    off, the main agent keeps the ordinary text answer."""
    task = MagicMock()

    enable_speech(task)
    monkeypatch.setattr(CFG, "LLM_SPEECH_ENABLED", False)
    monkeypatch.setattr(CFG, "LLM_SPEECH_STRUCTURED_REPLY", True)

    assert task.structured_speech_reply_getter() is False


@pytest.mark.asyncio
async def test_a_structured_reply_is_spoken_from_its_block(monkeypatch):
    monkeypatch.setenv("ZRB_LLM_SPEECH_STRUCTURED_REPLY", "true")
    session = _session()

    await session.handle_stop(
        _stop("<spoken>The parser is fixed.</spoken>\n\n`_KEY_RE` detail.")
    )

    assert session.speaker.said == ["The parser is fixed."]
    assert "no `<spoken>` block" not in session.create_live_context()


@pytest.mark.asyncio
async def test_an_empty_spoken_field_is_silence_not_a_missing_block(monkeypatch):
    monkeypatch.setenv("ZRB_LLM_SPEECH_STRUCTURED_REPLY", "true")
    session = _session()

    await session.handle_stop(_stop("<spoken></spoken>Only on the screen."))

    assert session.speaker.said == []
    assert "no `<spoken>` block" not in session.create_live_context()
