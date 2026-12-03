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


def test_enabling_speech_sets_the_flag_the_agent_reads():
    """The task that is spoken for is the only one that asks for the two-field
    answer; a delegated task never runs through `enable_speech`."""
    task = MagicMock()

    enable_speech(task, SpeechConfig(enabled=True, structured_reply=True))
    (register_hooks,) = task.append_hook_factory.call_args.args
    register_hooks(MagicMock())

    assert task.has_structured_speech_reply is True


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
