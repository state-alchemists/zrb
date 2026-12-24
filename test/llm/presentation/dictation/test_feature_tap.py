"""The dictation command's `start` and `stop`: a page's tap starts and stops
exactly one recording, whichever of the two reaches zrb first."""

import asyncio

import pytest

from zrb.llm.presentation.dictation import DictationConfig
from zrb.llm.presentation.dictation.feature import DictationSession
from zrb.llm.presentation.dictation.listen import Utterance

from .test_feature import FakeBackend, FakeUI


def _hold_microphone(monkeypatch):
    """Keep the microphone open until the recording is told to stop."""

    async def listen(config, should_listen, **kwargs):
        while should_listen():
            await asyncio.sleep(0)
        yield Utterance(b"run the tests", 0.0, 1.0)

    monkeypatch.setattr("zrb.llm.presentation.dictation.feature.listen", listen)
    monkeypatch.setattr(
        "zrb.llm.presentation.dictation.feature.import_audio", lambda: (None, None)
    )


def _voice(session: DictationSession):
    return session.create_commands()[0]


def _session() -> DictationSession:
    return DictationSession(
        DictationConfig(backend=FakeBackend(), commands=["/voice"]).resolve()
    )


@pytest.mark.asyncio
async def test_a_tap_starts_and_stops_one_recording(monkeypatch):
    _hold_microphone(monkeypatch)
    session = _session()
    ui = FakeUI()

    _voice(session).handle({"action": "start", "tap": "7"}, ui)
    assert session.is_recording
    reply = _voice(session).handle({"action": "stop", "tap": "7"}, ui)
    await asyncio.gather(*ui.background_tasks)

    assert not session.is_recording
    assert reply == "🎤 Stopping..."


@pytest.mark.asyncio
async def test_a_stop_that_arrives_first_cancels_its_start(monkeypatch):
    """A page that let go before its start reached zrb sends the stop anyway;
    the start that lands after it must not open the microphone."""
    _hold_microphone(monkeypatch)
    session = _session()
    ui = FakeUI()

    assert _voice(session).handle({"action": "stop", "tap": "7"}, ui) == (
        "🎤 Not recording."
    )
    reply = _voice(session).handle({"action": "start", "tap": "7"}, ui)

    assert not session.is_recording
    assert ui.background_tasks == set()
    assert reply == "🎤 That tap already ended."

    # The tap is spent: a new tap with the same id records again.
    _voice(session).handle({"action": "start", "tap": "7"}, ui)
    assert session.is_recording
    _voice(session).handle({"action": "stop", "tap": "7"}, ui)
    await asyncio.gather(*ui.background_tasks)


@pytest.mark.asyncio
async def test_start_joins_a_recording_already_running(monkeypatch):
    _hold_microphone(monkeypatch)
    session = _session()
    ui = FakeUI()

    _voice(session).handle({}, ui)
    reply = _voice(session).handle({"action": "start", "tap": "8"}, ui)

    assert session.is_recording
    assert len(ui.background_tasks) == 1
    assert reply == "🎤 Already recording."
    _voice(session).handle({"action": "stop"}, ui)
    await asyncio.gather(*ui.background_tasks)
    assert not session.is_recording


def test_stop_without_a_recording_says_so():
    session = _session()
    ui = FakeUI()

    reply = _voice(session).handle({"action": "STOP"}, ui)

    assert not session.is_recording
    assert reply == "🎤 Not recording."


def test_an_unknown_action_names_the_ones_there_are():
    session = _session()
    ui = FakeUI()

    reply = _voice(session).handle({"action": "pause"}, ui)

    assert not session.is_recording
    assert reply == "🎤 Unknown action 'pause'; use start or stop."


def test_the_command_takes_an_action_and_a_tap_and_completes_the_action():
    command = _voice(_session())

    assert command.args == ["action", "tap"]
    assert command.get_arg_completions("st") == ["start", "stop"]
    assert command.get_arg_completions("Sto") == ["stop"]
    assert command.get_arg_completions("x") == []


@pytest.mark.asyncio
async def test_a_stale_stop_leaves_another_taps_recording_alone(monkeypatch):
    """Tap 7's stop, late, must not cut off tap 8, nor a recording started
    from the keyboard: it only marks tap 7 ended."""
    _hold_microphone(monkeypatch)
    session = _session()
    ui = FakeUI()

    _voice(session).handle({"action": "start", "tap": "8"}, ui)
    reply = _voice(session).handle({"action": "stop", "tap": "7"}, ui)

    assert session.is_recording
    assert reply == "🎤 Not recording."
    assert _voice(session).handle({"action": "start", "tap": "7"}, ui) == (
        "🎤 That tap already ended."
    )
    _voice(session).handle({"action": "stop", "tap": "8"}, ui)
    await asyncio.gather(*ui.background_tasks)
    assert not session.is_recording

    _voice(session).handle({}, ui)
    _voice(session).handle({"action": "stop", "tap": "9"}, ui)
    assert session.is_recording
    _voice(session).handle({}, ui)
    await asyncio.gather(*ui.background_tasks)


@pytest.mark.asyncio
async def test_a_tap_that_joined_a_recording_may_stop_it(monkeypatch):
    _hold_microphone(monkeypatch)
    session = _session()
    ui = FakeUI()

    _voice(session).handle({}, ui)
    _voice(session).handle({"action": "start", "tap": "8"}, ui)
    reply = _voice(session).handle({"action": "stop", "tap": "8"}, ui)
    await asyncio.gather(*ui.background_tasks)

    assert reply == "🎤 Stopping..."
    assert not session.is_recording


def test_the_recording_command_is_never_held_behind_another_command():
    """It runs while thinking, which also keeps it out of the one-command
    guard: a tap's stop sent right behind its start is never refused."""
    command = _voice(_session())

    assert command.can_run_while_thinking
    assert command.can_run_from_remote
