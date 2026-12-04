"""The emotion of prompts and replies, read and fired as the Emotion hook."""

import pytest

from zrb.llm.capabilities.hook.contracts.interface import HookContext, HookResult
from zrb.llm.capabilities.hook.contracts.types import HookEvent
from zrb.llm.capabilities.hook.manager import HookManager
from zrb.llm.capabilities.prompt.manager import PromptManager
from zrb.llm.contracts.shared.ambient_state import (
    current_reply_emotion,
    input_provenance,
)
from zrb.llm.contracts.shared.feature_config import close_feature_sessions
from zrb.llm.contracts.shared.input_source import (
    DICTATION_INPUT,
    KEYBOARD_INPUT,
    InputProvenance,
)
from zrb.llm.presentation.emotion import EmotionConfig, enable_emotion
from zrb.llm.presentation.emotion.feature import EmotionSession


class PersistentHookTask:
    def __init__(self):
        self.hook_manager = HookManager(search_dirs=[])
        self.prompt_manager = PromptManager(include_sections=[])
        self.capability_factories = []

    def append_hook_factory(self, factory):
        factory(self.hook_manager)

    def append_capability_factory(self, factory):
        self.capability_factories.append(factory)

    def remove_capability_factory(self, factory):
        self.capability_factories.remove(factory)


def _prompt(text: str) -> HookContext:
    return HookContext(event=HookEvent.USER_PROMPT_SUBMIT, event_data={}, prompt=text)


def _said(tone: str) -> InputProvenance:
    return InputProvenance(
        "microphone", "dictation", transcription=True, tone=tone, tone_score=0.9
    )


async def _submit(session: EmotionSession, source: InputProvenance, text: str):
    token = input_provenance.set(source)
    try:
        await session.handle_user_prompt_submit(_prompt(text))
    finally:
        input_provenance.reset(token)


@pytest.fixture
def fired(monkeypatch):
    """Emotion hook contexts fired through the run's hook manager."""
    manager = HookManager(search_dirs=[])
    contexts: list[HookContext] = []

    async def record(context: HookContext) -> HookResult:
        contexts.append(context)
        return HookResult()

    manager.add_hook(record, events=[HookEvent.EMOTION])
    monkeypatch.setattr(
        "zrb.llm.presentation.emotion.feature.get_run_hook_manager", lambda: manager
    )
    return contexts


def _fired(contexts):
    return [(c.emotion_source, c.emotion) for c in contexts]


@pytest.mark.asyncio
async def test_the_users_tone_fires_as_the_reply_starts_then_the_replys(fired):
    session = EmotionSession(EmotionConfig(enabled=True))
    await _submit(session, _said("angry"), "this is broken again")
    assert fired == []

    await session.handle_stream_start()
    await session.handle_reply_emotion("sad")

    assert _fired(fired) == [("user", "angry"), ("assistant", "sad")]


@pytest.fixture
def emotion_state():
    """`current_reply_emotion`, put back as it was after the test."""
    token = current_reply_emotion.set("")
    yield current_reply_emotion
    current_reply_emotion.reset(token)


@pytest.mark.asyncio
async def test_a_new_turn_clears_the_emotion_the_last_one_left(fired, emotion_state):
    session = EmotionSession(EmotionConfig(enabled=True))
    emotion_state.set("happy")

    await _submit(session, KEYBOARD_INPUT, "next question")
    await session.handle_stream_start()

    assert emotion_state.get() == ""


@pytest.mark.asyncio
async def test_a_later_round_of_the_same_turn_keeps_the_emotion(fired, emotion_state):
    session = EmotionSession(EmotionConfig(enabled=True))
    await _submit(session, KEYBOARD_INPUT, "what changed")
    await session.handle_stream_start()
    emotion_state.set("happy")

    await session.handle_stream_start()

    assert emotion_state.get() == "happy"


@pytest.mark.asyncio
async def test_an_emoji_typed_or_a_turn_without_a_tone_fires_nothing(fired):
    session = EmotionSession(EmotionConfig(enabled=True))
    await _submit(session, KEYBOARD_INPUT, "we shipped it 😊")
    await session.handle_stream_start()
    await _submit(session, DICTATION_INPUT, "we shipped it")
    await session.handle_stream_start()

    assert fired == []


@pytest.mark.asyncio
async def test_a_tone_a_turn_never_streamed_is_not_given_to_the_next(fired):
    session = EmotionSession(EmotionConfig(enabled=True))
    await _submit(session, _said("angry"), "fix it")
    await _submit(session, DICTATION_INPUT, "never mind")

    await session.handle_stream_start()

    assert fired == []


def _stop(event_data: dict) -> HookContext:
    return HookContext(event=HookEvent.STOP, event_data=event_data, prompt="")


@pytest.mark.asyncio
async def test_the_tone_a_voice_reply_names_fires_at_the_stop(fired):
    """A `final_result` reply has no text part to read an emoji from, so its
    `emotion` field is the only thing that can reach the Emotion hook."""
    session = EmotionSession(EmotionConfig(enabled=True))

    await session.handle_structured_emotion(_stop({"emotion": "happy"}))

    assert _fired(fired) == [("assistant", "happy")]


@pytest.mark.asyncio
async def test_a_text_turn_fires_no_tone_at_the_stop(fired):
    """Its emoji fired while the reply streamed; the payload carries an empty
    field, and firing that would tell a hook the reply had no feeling."""
    session = EmotionSession(EmotionConfig(enabled=True))

    await session.handle_structured_emotion(_stop({"emotion": ""}))
    await session.handle_structured_emotion(_stop({}))

    assert fired == []


@pytest.mark.asyncio
async def test_a_sub_agents_tone_does_not_reach_the_users_avatar(fired):
    session = EmotionSession(EmotionConfig(enabled=True))

    await session.handle_structured_emotion(
        _stop({"emotion": "angry", "nested_run": True})
    )

    assert fired == []


def test_a_disabled_session_adds_no_capability_and_no_prompt():
    session = EmotionSession(EmotionConfig(enabled=False))

    assert session.create_capabilities() == []
    assert session.create_live_context() == ""


def test_a_structured_reply_asks_for_no_emoji():
    """The tone is the reply's `emotion` field, so the emoji prompt would be a
    second rule for the same thing."""
    task = PersistentHookTask()
    task.structured_speech_reply_getter = lambda: True
    enable_emotion(task, EmotionConfig(enabled=True))
    try:
        ((_, build),) = task.prompt_manager.get_live_contexts()

        assert build(None) == ""
    finally:
        close_feature_sessions("")


def test_a_text_reply_still_asks_for_the_emoji():
    task = PersistentHookTask()
    task.structured_speech_reply_getter = lambda: False
    enable_emotion(task, EmotionConfig(enabled=True))
    try:
        ((_, build),) = task.prompt_manager.get_live_contexts()

        assert "😊 happy" in build(None)
    finally:
        close_feature_sessions("")


def test_the_getter_is_read_when_the_prompt_is_built():
    """`/speech` can be switched on after `enable_emotion`, so the answer is
    read per prompt rather than once at registration."""
    task = PersistentHookTask()
    is_structured = False
    task.structured_speech_reply_getter = lambda: is_structured
    enable_emotion(task, EmotionConfig(enabled=True))
    try:
        ((_, build),) = task.prompt_manager.get_live_contexts()

        assert "😊 happy" in build(None)

        is_structured = True

        assert build(None) == ""
    finally:
        close_feature_sessions("")


def test_an_enabled_session_adds_the_reply_capability():
    from zrb.llm.presentation.emotion.reply import ReplyEmotion

    (capability,) = EmotionSession(EmotionConfig(enabled=True)).create_capabilities()

    assert isinstance(capability, ReplyEmotion)


def test_enable_emotion_twice_registers_once():
    task = PersistentHookTask()
    enable_emotion(task, EmotionConfig(enabled=True))
    enable_emotion(task, EmotionConfig(enabled=True))
    try:
        providers = task.prompt_manager.get_live_contexts()
        assert [name for name, _ in providers] == ["emotion"]
        assert "😊 happy" in providers[0][1](None)
        assert len(task.capability_factories) == 1
        assert len(task.capability_factories[0](None)) == 1
    finally:
        close_feature_sessions("")


def test_closing_takes_the_hooks_back_out():
    manager = HookManager(search_dirs=[])
    session = EmotionSession(EmotionConfig(enabled=True))
    session.register_hooks(manager)
    session.register_hooks(manager)
    assert len(manager.registry.get_hooks(HookEvent.USER_PROMPT_SUBMIT)) == 1
    assert len(manager.registry.get_hooks(HookEvent.STOP)) == 1

    session.close()

    assert manager.registry.get_hooks(HookEvent.USER_PROMPT_SUBMIT) == []
    assert manager.registry.get_hooks(HookEvent.STOP) == []
