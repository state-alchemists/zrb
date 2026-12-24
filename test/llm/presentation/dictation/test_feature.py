import asyncio
from contextlib import contextmanager
from unittest.mock import MagicMock

import pytest

from zrb.config.config import CFG
from zrb.contextvars import current_chat_session_id
from zrb.llm.contracts.shared.feature_config import reset_session_ui, set_session_ui
from zrb.llm.contracts.shared.input_source import DICTATION_INPUT
from zrb.llm.presentation.dictation import (
    DICTATION_OFF,
    HANDS_FREE,
    PUSH_TO_TALK,
    AnyDictationBackend,
    DictationConfig,
    enable_dictation,
    get_dictation_mode,
)
from zrb.llm.presentation.dictation.feature import DictationSession
from zrb.llm.presentation.dictation.listen import MicState, Utterance
from zrb.llm.presentation.ui.trigger import TriggerReply


class FakeBackend(AnyDictationBackend):
    """Transcribes each clip to the text it was built from."""

    def __init__(self, fail_on: bytes = b""):
        self.fail_on = fail_on
        self.prepared = 0

    async def prepare(self, report):
        self.prepared += 1
        report("getting ready")

    async def transcribe(self, audio: bytes) -> str:
        if self.fail_on and audio == self.fail_on:
            raise RuntimeError("garbled")
        return audio.decode()


class FakeUI:
    display = input = tools = property(lambda self: self)

    def __init__(self):
        self.background_tasks: set = set()
        self.outputs: list[str] = []
        self.inserted: list[str] = []
        self.submitted: list[tuple[str, object]] = []
        self.answers: list[str] = []
        self.badges: list[tuple[str, str | None]] = []
        self.is_waiting_for_answer = False
        self.pending_answer_since: float | None = None

    def set_status_badge(self, key, text):
        self.badges.append((key, text))

    def append_to_output(self, text):
        self.outputs.append(text)

    def insert_input_text(self, text):
        self.inserted.append(text)

    def submit_message(self, text, source=None):
        self.submitted.append((text, source))

    def submit_answer(self, text):
        self.answers.append(text)


@contextmanager
def _as_session(name: str):
    """Run the block as chat session *name*, the way the web runner does."""
    token = current_chat_session_id.set(name)
    try:
        yield
    finally:
        current_chat_session_id.reset(token)


def _session(**config) -> DictationSession:
    return DictationSession(DictationConfig(backend=FakeBackend(), **config).resolve())


def _fake_listen(monkeypatch, *said: tuple[str, float, float]):
    """Make the microphone hear each `(text, started_at, ended_at)` tuple."""
    heard = []

    async def listen(
        config,
        should_listen,
        keep_partial=False,
        on_state=None,
        on_barge_in=None,
        **kwargs,
    ):
        heard.append(keep_partial)
        for text, started_at, ended_at in said:
            if not should_listen():
                return
            if on_state is not None:
                on_state(MicState.HEARING)
                on_state(MicState.LISTENING)
            yield Utterance(text.encode(), started_at, ended_at)

    monkeypatch.setattr("zrb.llm.presentation.dictation.feature.listen", listen)
    monkeypatch.setattr(
        "zrb.llm.presentation.dictation.feature.import_audio", lambda: (None, None)
    )
    return heard


async def _trigger_replies(session: DictationSession, count: int) -> list[TriggerReply]:
    stream = session.listen_hands_free()
    replies = [await anext(stream) for _ in range(count)]
    await stream.aclose()
    return replies


@pytest.mark.asyncio
async def test_push_to_talk_submits_through_the_typing_path(monkeypatch):
    """Push-to-talk is another way of typing (ADR-0082): the words are
    submitted the way typed ones are, so they queue as they do — the fact that
    they were spoken changes nothing about delivery."""
    heard = _fake_listen(monkeypatch, ("run the tests", 0.0, 1.0))
    session = _session(commands=["/voice"])
    ui = FakeUI()

    session.create_commands()[0].handle({}, ui)
    assert session.is_recording
    await asyncio.gather(*ui.background_tasks)
    await asyncio.sleep(0)

    assert ui.submitted == [("run the tests", DICTATION_INPUT)]
    assert ui.inserted == []
    assert heard == [True]  # speech cut off by the stop is kept
    assert not session.is_recording
    assert any("getting ready" in output for output in ui.outputs)
    assert any("✅ FakeBackend ready" in output for output in ui.outputs)
    assert any("Transcribed and queued" in output for output in ui.outputs)
    assert [text for _, text in ui.badges] == [
        "🔴 recording… (/voice or a pause to stop)",
        "📝 transcribing…",
        None,
    ]


@pytest.mark.asyncio
async def test_push_to_talk_answers_a_prompt_that_was_already_waiting(monkeypatch):
    """A prompt already on screen when the user pressed /voice is the prompt
    the words answer, the way Enter answers it."""
    _fake_listen(monkeypatch, ("yes", 0.0, 1.0))
    session = _session(commands=["/voice"])
    ui = FakeUI()
    ui.is_waiting_for_answer = True

    session.create_commands()[0].handle({}, ui)
    # The prompt predates the recording: it is what the words are said to.
    ui.pending_answer_since = asyncio.get_running_loop().time() - 5
    await asyncio.gather(*ui.background_tasks)
    await asyncio.sleep(0)

    assert ui.answers == ["yes"]
    assert ui.submitted == []
    assert any("sent as the answer" in output for output in ui.outputs)


@pytest.mark.asyncio
async def test_words_said_before_a_prompt_appeared_do_not_answer_it(monkeypatch):
    """A prompt that showed up while the words were transcribed is not
    something those words can approve (ADR-0082)."""
    _fake_listen(monkeypatch, ("yes", 0.0, 1.0))
    session = _session(commands=["/voice"])
    ui = FakeUI()

    session.create_commands()[0].handle({}, ui)
    # A tool approval appears a second after recording began, still running.
    ui.is_waiting_for_answer = True
    ui.pending_answer_since = asyncio.get_running_loop().time() + 60
    await asyncio.gather(*ui.background_tasks)
    await asyncio.sleep(0)

    assert ui.answers == []
    assert ui.submitted == [("yes", DICTATION_INPUT)]


@pytest.mark.parametrize("said", ["Thank you.", "test test test", "you"])
@pytest.mark.asyncio
async def test_push_to_talk_keeps_what_hands_free_takes_for_noise(monkeypatch, said):
    """Push-to-talk uses full `transcribe`, bypassing hands-free noise guards."""

    class ScoringBackend(FakeBackend):
        async def transcribe_speech(self, audio: bytes) -> str:
            return ""

    _fake_listen(monkeypatch, (said, 0.0, 1.0))
    session = DictationSession(
        DictationConfig(backend=ScoringBackend(), commands=["/voice"]).resolve()
    )
    ui = FakeUI()

    session.create_commands()[0].handle({}, ui)
    await asyncio.gather(*ui.background_tasks)
    await asyncio.sleep(0)

    assert ui.submitted == [(said, DICTATION_INPUT)]


@pytest.mark.asyncio
async def test_hands_free_transcribes_without_what_the_backend_scores_as_noise(
    monkeypatch,
):
    class ScoringBackend(FakeBackend):
        async def transcribe_speech(self, audio: bytes) -> str:
            return audio.decode().replace("um ", "")

    _fake_listen(monkeypatch, ("um run the tests", 0.0, 1.0))
    session = DictationSession(
        DictationConfig(backend=ScoringBackend(), mode="hands_free").resolve()
    )

    replies = await _trigger_replies(session, 1)

    assert [reply.text for reply in replies] == ["run the tests"]


@pytest.mark.asyncio
async def test_the_badge_names_the_service_a_session_listens_through(monkeypatch):
    """The listening badge names configured services but omits the default."""

    _fake_listen(monkeypatch, ("run the tests", 0.0, 1.0))
    named = DictationSession(
        DictationConfig(backend="moonshine", mode="hands_free").resolve()
    )
    # Stub the backend because building the configured one loads a model.
    named.backend = FakeBackend()
    plain = _session(mode="hands_free")

    badges: dict[str, list[str | None]] = {}
    for label, session in (("named", named), ("plain", plain)):
        ui = FakeUI()
        set_session_ui(ui)
        try:
            await _trigger_replies(session, 1)
        finally:
            reset_session_ui()
        badges[label] = [text for _, text in ui.badges]

    assert "🎤 listening · moonshine" in badges["named"]
    assert "🎤 listening" in badges["plain"]


@pytest.mark.asyncio
async def test_push_to_talk_says_so_when_nothing_was_heard(monkeypatch):
    _fake_listen(monkeypatch)
    session = _session(commands=["/voice"])
    ui = FakeUI()

    session.create_commands()[0].handle({}, ui)
    await asyncio.gather(*ui.background_tasks)
    await asyncio.sleep(0)

    assert ui.inserted == []
    assert any("Heard nothing" in output for output in ui.outputs)


@pytest.mark.asyncio
async def test_the_command_again_stops_the_recording(monkeypatch):
    stopped = asyncio.Event()

    async def listen(
        config,
        should_listen,
        keep_partial=False,
        on_state=None,
        on_barge_in=None,
        **kwargs,
    ):
        while should_listen():
            await asyncio.sleep(0)
        stopped.set()
        yield Utterance(b"half a sentence", 0.0, 1.0)

    monkeypatch.setattr("zrb.llm.presentation.dictation.feature.listen", listen)
    session = _session(commands=["/voice"])
    ui = FakeUI()
    voice = session.create_commands()[0]

    voice.handle({}, ui)
    await asyncio.sleep(0)
    assert voice.handle({}, ui) == "🎤 Stopping..."
    await asyncio.gather(*ui.background_tasks)

    assert stopped.is_set()
    assert ui.submitted == [("half a sentence", DICTATION_INPUT)]


@pytest.mark.asyncio
async def test_enable_dictation_reads_cfg_when_a_session_starts(monkeypatch):
    chat = MagicMock()
    enable_dictation(chat, DictationConfig(backend=FakeBackend()))
    (create_commands,) = chat.append_custom_command.call_args.args
    (hands_free,) = chat.append_trigger.call_args.args

    monkeypatch.setattr(CFG, "LLM_DICTATION_COMMANDS", ["/talk"])
    monkeypatch.setattr(CFG, "LLM_DICTATION_HANDS_FREE_COMMANDS", ["/listen"])
    assert [c.command for c in create_commands()] == ["/talk", "/listen"]


@pytest.mark.asyncio
async def test_enabled_trigger_relays_the_session_replies(monkeypatch):
    _fake_listen(monkeypatch, ("hello", 0, 1))
    chat = MagicMock()
    enable_dictation(chat, DictationConfig(mode="hands_free", backend=FakeBackend()))
    (hands_free,) = chat.append_trigger.call_args.args

    stream = hands_free()
    reply = await anext(stream)
    await stream.aclose()

    assert reply == TriggerReply("hello", approval="hello", started_at=0, send_now=True)


@pytest.mark.asyncio
async def test_two_sessions_hands_free_state_is_their_own(monkeypatch):
    _fake_listen(monkeypatch, ("run the tests", 0.0, 1.0))
    chat = MagicMock()
    enable_dictation(
        chat,
        DictationConfig(
            commands=[],
            hands_free_commands=["/handsfree"],
            backend=FakeBackend(),
        ),
    )
    (create_commands,) = chat.append_custom_command.call_args.args
    (hands_free,) = chat.append_trigger.call_args.args

    with _as_session("first"):
        (first,) = create_commands()
        assert first.handle({}, None) == "🎤 Hands-free on"
        first_stream = hands_free()
        assert (await asyncio.wait_for(anext(first_stream), 5)).text == "run the tests"
        await first_stream.aclose()

    with _as_session("second"):
        second_stream = hands_free()
        waiting = asyncio.ensure_future(anext(second_stream))
        await asyncio.sleep(0.1)
        # The second session's own hands-free is off, whatever the first did.
        assert not waiting.done()
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting


@pytest.mark.asyncio
async def test_enabling_dictation_again_uses_the_new_config(monkeypatch):
    """The second enable call supplies configuration to later sessions."""
    _fake_listen(monkeypatch, ("run the tests", 0.0, 1.0))
    chat = MagicMock()

    enable_dictation(
        chat,
        DictationConfig(
            commands=["/first"], hands_free_commands=[], backend=FakeBackend()
        ),
    )
    (first_commands,) = chat.append_custom_command.call_args.args
    assert [c.command for c in first_commands()] == ["/first"]

    enable_dictation(
        chat,
        DictationConfig(
            commands=["/second"], hands_free_commands=[], backend=FakeBackend()
        ),
    )
    (second_commands,) = chat.append_custom_command.call_args.args
    assert [c.command for c in second_commands()] == ["/second"]


def test_an_unknown_backend_does_not_break_a_session_that_never_uses_it(monkeypatch):
    monkeypatch.setattr(
        "zrb.llm.presentation.dictation.feature.import_audio", lambda: (None, None)
    )
    session = DictationSession(
        DictationConfig(
            backend="nonesuch", commands=["/voice"], hands_free_commands=["/handsfree"]
        ).resolve()
    )
    voice, hands_free = session.create_commands()

    assert "unknown dictation backend" in voice.handle({}, FakeUI())
    assert not session.is_recording
    assert "unknown dictation backend" in hands_free.handle({}, None)
    assert not session.is_hands_free


@pytest.mark.asyncio
async def test_a_recording_cancelled_before_it_starts_can_be_started_again(
    monkeypatch,
):
    _fake_listen(monkeypatch)
    session = _session(commands=["/voice"])
    ui = FakeUI()
    voice = session.create_commands()[0]

    voice.handle({}, ui)
    for task in ui.background_tasks:
        task.cancel()
    await asyncio.gather(*ui.background_tasks, return_exceptions=True)
    await asyncio.sleep(0)

    assert not session.is_recording
    assert voice.handle({}, ui) == ""
    await asyncio.gather(*ui.background_tasks)


def test_the_mode_follows_the_hands_free_command(monkeypatch):
    """A page holding the microphone reads this to know whether to listen on
    its own or wait for a tap."""
    _fake_listen(monkeypatch)
    with _as_session("mode-follows"):
        session = _session(hands_free_commands=["/handsfree"])
        assert get_dictation_mode() == PUSH_TO_TALK
        session.toggle_hands_free({}, None)
        assert get_dictation_mode() == HANDS_FREE
        session.toggle_hands_free({}, None)
        assert get_dictation_mode() == PUSH_TO_TALK


def test_a_session_started_hands_free_says_so():
    with _as_session("starts-hands-free"):
        _session(mode="hands_free")
        assert get_dictation_mode() == HANDS_FREE


def test_each_chat_session_has_its_own_mode(monkeypatch):
    _fake_listen(monkeypatch)
    with _as_session("first-mode"):
        first = _session()
        first.toggle_hands_free({}, None)
    with _as_session("second-mode"):
        _session()
        assert get_dictation_mode() == PUSH_TO_TALK
    assert get_dictation_mode("first-mode") == HANDS_FREE


def test_no_dictation_and_an_ended_one_are_both_off():
    assert get_dictation_mode("never-had-dictation") == DICTATION_OFF
    with _as_session("ends"):
        session = _session(mode="hands_free")
        session.close()
        assert get_dictation_mode() == DICTATION_OFF
