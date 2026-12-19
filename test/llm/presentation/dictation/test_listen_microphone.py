"""The microphone itself: opening it, which device it opens, and recording.

`listen` and `record` both go through `open_microphone`, so this is where a
device that will not start is retried, and where the report says which device it
was asked for and what names another. The microphone is a fake `sounddevice`
whose `InputStream` hands its callback to the test, which then plays blocks into
it. Opening it is `zrb.llm.presentation.dictation.microphone`'s job; this file exercises it
through the two entry points that use it.
"""

import asyncio
import threading
import types
from contextlib import aclosing
from unittest.mock import MagicMock, patch

import pytest

from zrb.llm.presentation.dictation.config import DictationConfig
from zrb.llm.presentation.dictation.listen import listen, record
from zrb.llm.presentation.dictation.microphone import to_device

np = pytest.importorskip("numpy")


class FakeStream:
    """A `sounddevice.InputStream`: started by `open_microphone`, closed when
    the listening stops."""

    def __init__(self):
        self.is_started = False
        self.is_closed = False

    def start(self):
        self.is_started = True

    def close(self):
        self.is_closed = True

    @property
    def active(self):
        # PortAudio's word on whether the stream is still alive; the
        # listening checks it on an idle tick.
        return not self.is_closed


def _fake_sounddevice(captured):
    def make_stream(**kwargs):
        captured.update(kwargs)
        return FakeStream()

    fake_sd = MagicMock()
    fake_sd.InputStream.side_effect = make_stream
    return fake_sd


def _holds_for(checks):
    """A should_record/should_listen that holds for *checks* calls."""
    remaining = [checks]

    def should_continue():
        remaining[0] -= 1
        return remaining[0] >= 0

    return should_continue


def _block(value):
    return np.full((2, 1), value, dtype=np.float32)


def _pcm(*values):
    return (np.array(values, dtype=np.float32) * 32767).astype(np.int16).tobytes()


async def _play(captured, blocks):
    while "callback" not in captured:  # the stream opens on a thread
        await asyncio.sleep(0.001)
    for block in blocks:
        captured["callback"](block, len(block), None, None)


def _listen_config(**overrides):
    # 0.1 s blocks: speech starts at a loud block and ends after 2 quiet ones.
    return DictationConfig(
        threshold=0.1,
        silence=0.2,
        min_speech=0.1,
        max_utterance=10,
        pre_roll=0.1,
        **overrides,
    )


async def _captured_stream_options(config, blocks):
    """Drive one `listen` over *blocks*, returning what `InputStream` was asked
    for alongside the utterances it produced."""
    captured = {}

    async def consume():
        stream = listen(config, _holds_for(len(blocks)))
        return [utterance async for utterance in stream]

    with (
        patch.dict("sys.modules", {"sounddevice": _fake_sounddevice(captured)}),
        patch("zrb.llm.presentation.dictation.listen.is_speaking", return_value=False),
    ):
        task = asyncio.create_task(consume())
        await _play(captured, blocks)
        return await task, captured


# --- record ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_record_returns_captured_blocks_as_int16_pcm():
    captured = {}
    with patch.dict("sys.modules", {"sounddevice": _fake_sounddevice(captured)}):
        task = asyncio.create_task(record(_holds_for(2)))
        await _play(captured, [_block(0.5), _block(0.25)])
        result = await task

    assert result == _pcm(0.5, 0.5, 0.25, 0.25)
    assert captured["samplerate"] == 16000
    assert captured["channels"] == 1


@pytest.mark.asyncio
async def test_record_closes_the_stream_off_the_event_loop():
    """A stream's close can block; on the loop it would freeze the UI."""
    closed_on = []
    loop_thread = threading.get_ident()
    stream = MagicMock()
    stream.close.side_effect = lambda: closed_on.append(threading.get_ident())
    fake_sd = MagicMock()
    fake_sd.InputStream.return_value = stream

    with patch.dict("sys.modules", {"sounddevice": fake_sd}):
        await record(_holds_for(1))

    assert len(closed_on) == 1
    assert closed_on[0] != loop_thread


@pytest.mark.asyncio
async def test_record_closes_the_stream_when_it_is_cancelled():
    stream = MagicMock()
    fake_sd = MagicMock()
    fake_sd.InputStream.return_value = stream

    with patch.dict("sys.modules", {"sounddevice": fake_sd}):
        task = asyncio.create_task(record(lambda: True))
        await asyncio.sleep(0.2)  # the stream opens on a thread
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    stream.close.assert_called_once()


@pytest.mark.asyncio
async def test_record_returns_empty_bytes_when_nothing_recorded():
    with patch.dict("sys.modules", {"sounddevice": _fake_sounddevice({})}):
        assert await record(lambda: False) == b""


@pytest.mark.asyncio
async def test_record_keeps_waiting_through_a_silent_microphone():
    with patch.dict("sys.modules", {"sounddevice": _fake_sounddevice({})}):
        assert await record(_holds_for(2)) == b""


@pytest.mark.asyncio
async def test_record_explains_a_microphone_that_will_not_open():
    fake_sd = MagicMock()
    fake_sd.InputStream.side_effect = OSError("no device")
    with patch.dict("sys.modules", {"sounddevice": fake_sd}):
        with pytest.raises(RuntimeError, match="Cannot open microphone: no device"):
            await record(lambda: True)


@pytest.mark.asyncio
async def test_a_drop_of_captured_audio_is_reported_once_in_a_window(caplog):
    """PortAudio's `status.input_overflow` is audio the microphone could not
    capture in time — a hole in what somebody said — so the silence is
    explained, without repeating itself while the drop keeps happening."""
    captured = {}
    dropped = types.SimpleNamespace(
        input_underflow=False,
        input_overflow=True,
        output_underflow=False,
        output_overflow=False,
    )
    is_listening = [True]

    async def consume():
        async with aclosing(listen(_listen_config(), lambda: is_listening[0])) as mic:
            return [utterance async for utterance in mic]

    with (
        patch.dict("sys.modules", {"sounddevice": _fake_sounddevice(captured)}),
        patch("zrb.llm.presentation.dictation.listen.is_speaking", return_value=False),
    ):
        task = asyncio.create_task(consume())
        await _play(captured, [_block(0.0)])
        for _ in range(2):
            captured["callback"](_block(0.5), 2, None, dropped)
        # A stamp is all the capture does before the event loop has spoken:
        # saying it in the callback could itself drop the next blocks.
        assert caplog.text.count("dropped audio") == 0
        for _ in range(10):
            await asyncio.sleep(0)
            if "dropped audio" in caplog.text:
                break
        assert caplog.text.count("dropped audio") == 1
        is_listening[0] = False
        await asyncio.wait_for(task, timeout=5)

    assert caplog.text.count("dropped audio") == 1


# --- opening the microphone --------------------------------------------------


@pytest.mark.asyncio
async def test_the_device_it_was_asked_for_reaches_portaudio():
    """`device` reaches PortAudio.

    Which device PortAudio opens is the usual difference between a microphone
    that starts and one that times out — `pulse` and `default` on a Linux or WSL
    machine are not the same microphone — so the setting that names one has to
    arrive.
    """
    utterances, captured = await _captured_stream_options(
        _listen_config(device="pulse"), [_block(0.0)]
    )

    assert utterances == []
    assert captured["device"] == "pulse"


@pytest.mark.parametrize(
    "setting, expected",
    [
        ("2", 2),
        (" 3 ", 3),
        ("pulse", "pulse"),
        ("HDA Intel PCH", "HDA Intel PCH"),
        ("", None),
        (None, None),
    ],
)
def test_to_device_reads_an_index_out_of_the_setting(setting, expected):
    """A digit setting is an index; anything else is a name to match.

    `sounddevice` reads an `int` as an index and a `str` as a name, so the number
    has to be read out of the setting before it is handed over. Empty or unset
    stays PortAudio's own default.
    """
    assert to_device(setting) == expected


@pytest.mark.asyncio
async def test_a_numeric_device_setting_reaches_portaudio_as_an_index():
    """The index the setting documents reaches PortAudio as a number.

    The setting is a string, and `sounddevice` reads a string as a name to match
    among the devices it finds, so "2" matches nothing unless it is converted:
    the documented index selection must still open a device.
    """
    utterances, captured = await _captured_stream_options(
        _listen_config(device="2"), [_block(0.0)]
    )

    assert utterances == []
    assert captured["device"] == 2


@pytest.mark.asyncio
async def test_a_start_that_fails_is_tried_again():
    """One miss at starting the microphone does not end the listening.

    PortAudio gives the thread it starts one second to come up and reports
    `paTimedOut` when it misses; a machine that stalls misses it, for reasons
    that have nothing to do with zrb, and the stall is over by the time the call
    returns.
    """
    captured = {}
    started = []

    class FlakyStream(FakeStream):
        def start(self):
            started.append(self)
            if len(started) == 1:
                raise RuntimeError("Error starting stream: Wait timed out")
            super().start()

    def make_stream(**kwargs):
        captured.update(kwargs)
        return FlakyStream()

    flaky_sd = MagicMock()
    flaky_sd.InputStream.side_effect = make_stream
    blocks = [_block(0.0), _block(0.5), _block(0.5), _block(0.0), _block(0.0)]

    async def consume():
        stream = listen(_listen_config(), _holds_for(len(blocks)), keep_partial=True)
        return [utterance async for utterance in stream]

    with (
        patch.dict("sys.modules", {"sounddevice": flaky_sd}),
        patch("zrb.llm.presentation.dictation.listen.is_speaking", return_value=False),
    ):
        task = asyncio.create_task(consume())
        await _play(captured, blocks)
        utterances = await task

    assert len(utterances) == 1
    assert len(started) == 2
    # The stream that never started was closed before another was tried.
    assert started[0].is_closed
    assert started[1].is_started


@pytest.mark.asyncio
async def test_a_failed_stream_that_will_not_close_does_not_end_the_retries(caplog):
    """A close that fails must not lose the retry, nor the report.

    `open_microphone` closes the stream that never started before it tries
    another. sounddevice's `ignore_errors` default swallows PortAudio's own
    errors, but a close that raises anyway would escape the `except` and take the
    remaining attempts with it, and the message naming the device — so the close
    is best-effort and what it failed with is logged instead.
    """
    captured = {}
    started = []

    class UnclosableStream(FakeStream):
        def start(self):
            started.append(self)
            if len(started) == 1:
                raise RuntimeError("Error starting stream: Wait timed out")
            super().start()

        def close(self):
            if not self.is_started:
                raise RuntimeError("Error closing stream")
            super().close()

    def make_stream(**kwargs):
        captured.update(kwargs)
        return UnclosableStream()

    unclosable_sd = MagicMock()
    unclosable_sd.InputStream.side_effect = make_stream
    blocks = [_block(0.0), _block(0.5), _block(0.5), _block(0.0), _block(0.0)]

    async def consume():
        stream = listen(_listen_config(), _holds_for(len(blocks)), keep_partial=True)
        return [utterance async for utterance in stream]

    with (
        patch.dict("sys.modules", {"sounddevice": unclosable_sd}),
        patch("zrb.llm.presentation.dictation.listen.is_speaking", return_value=False),
    ):
        task = asyncio.create_task(consume())
        await _play(captured, blocks)
        utterances = await task

    assert len(started) == 2
    assert started[1].is_started
    assert len(utterances) == 1
    assert "Error closing stream" in caplog.text


@pytest.mark.asyncio
async def test_a_microphone_that_will_not_start_says_which_device_it_tried():
    """The device is named, because the PortAudio message alone does not say it.

    "Wait timed out" with `PaErrorCode -9987` says nothing about what to change;
    the device PortAudio was asked for, and the setting that names another, are
    the difference between a report a user can act on and one they cannot.
    """

    class DeadStream(FakeStream):
        def start(self):
            raise RuntimeError("Error starting stream: Wait timed out")

    dead_sd = MagicMock()
    dead_sd.InputStream.side_effect = lambda **kwargs: DeadStream()

    with patch.dict("sys.modules", {"sounddevice": dead_sd}):
        with pytest.raises(RuntimeError) as raised:
            async with aclosing(
                listen(_listen_config(device="pulse"), _holds_for(1))
            ) as mic:
                await anext(mic)

    message = str(raised.value)
    assert "Error starting stream: Wait timed out" in message
    assert "device 'pulse'" in message
    assert "LLM_DICTATION_DEVICE" in message


@pytest.mark.asyncio
async def test_a_start_that_fails_after_the_wait_is_cancelled_is_still_closed():
    """Ctrl+C while `start()` stalls leaves its stream to the thread: a start
    that then fails must close it, as one that succeeds is."""
    release = threading.Event()
    streams = []

    class StallingStream(FakeStream):
        def start(self):
            streams.append(self)
            release.wait(5)
            raise RuntimeError("Error starting stream: Wait timed out")

    stalling_sd = MagicMock()
    stalling_sd.InputStream.side_effect = lambda **kwargs: StallingStream()

    async def consume():
        async with aclosing(listen(_listen_config(), _holds_for(1))) as mic:
            await anext(mic)

    with patch.dict("sys.modules", {"sounddevice": stalling_sd}):
        task = asyncio.create_task(consume())
        while not streams:
            await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        release.set()
        for _ in range(100):
            if streams[0].is_closed:
                break
            await asyncio.sleep(0.01)

    assert streams[0].is_closed


@pytest.mark.asyncio
async def test_record_with_a_config_opens_its_device():
    captured = {}

    with patch.dict("sys.modules", {"sounddevice": _fake_sounddevice(captured)}):
        task = asyncio.create_task(record(_holds_for(1), _listen_config(device="2")))
        await asyncio.sleep(0)
        await task

    assert captured["device"] == 2
    assert captured["blocksize"] == 1600
