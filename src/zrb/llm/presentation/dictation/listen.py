"""Cutting the microphone stream into utterances by loudness and silence.

`UtteranceCutter` is the pure part — blocks in, finished utterances out — so it
is testable without a microphone. `listen` feeds it from a stream `microphone.py`
opened, and `record` runs one while a button is held; opening the device, echo
cancellation and the messages a failed open prints are that module's. The
blocks' backlog and the stream's reopening are `listen_capture.py`; what each
block is run through is `listen_blocks.py`.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncGenerator, Callable
from contextlib import aclosing
from functools import partial
from typing import Any

from zrb.llm.contracts.util.audio_devices import DeviceWatcher
from zrb.llm.presentation.dictation.config import DictationConfig
from zrb.llm.presentation.dictation.cutter import (  # noqa: F401
    MicState,
    Utterance,
    UtteranceCutter,
    get_block_seconds,
    to_blocks,
    to_pcm,
)
from zrb.llm.presentation.dictation.listen_blocks import (
    BlockHandler,
    BlockReports,
    CreateStream,
    UtteranceStreamer,
)
from zrb.llm.presentation.dictation.listen_capture import (
    Backlog,
    CapturedBlock,
    MicrophoneSource,
    OverflowReport,
)
from zrb.llm.presentation.dictation.microphone import (
    SAMPLE_RATE,
    close_microphone,
    import_audio,
    is_echo_cancel_usable,
    open_microphone,
)
from zrb.llm.presentation.page_transport import is_page_voice_selected
from zrb.llm.presentation.speech.player import is_speaking

logger = logging.getLogger(__name__)

# How often the device list is re-read while listening, to follow a microphone
# or speakers being plugged, unplugged or made the default.
DEVICE_WATCH_SECONDS = 2.0
# How often a push-to-talk recording checks whether to stop.
_RECORD_POLL_SECONDS = 0.1


async def listen(
    config: DictationConfig,
    should_listen: Callable[[], bool],
    keep_partial: bool = False,
    on_state: Callable[[MicState], None] | None = None,
    on_barge_in: Callable[[], None] | None = None,
    create_stream: "CreateStream | None" = None,
    on_partial: Callable[[str], None] | None = None,
    on_barge_in_dropped: Callable[[], None] | None = None,
    on_partial_over_zrb: Callable[[bool], None] | None = None,
) -> AsyncGenerator[Utterance, None]:
    """Yield utterances from the default microphone while *should_listen*
    holds; the microphone closes once it stops holding. With *keep_partial*,
    speech cut off by that is yielded too. *on_state* is called with the
    `MicState` whenever it changes, starting with the first block.
    *on_barge_in* is called once per utterance, as soon as it has talked over
    zrb long enough to count as an interruption (`UtteranceCutter`), before
    the utterance ends. *on_partial_over_zrb* receives whether the current
    streamed partial belongs to speech loud over zrb, even when it is too short
    to count as a barge-in.

    With *create_stream* returning a stream (`AnyTranscriptionStream`), each
    utterance is fed to one while it is spoken, handed over on its
    `Utterance.stream`, and *on_partial* sees the transcript so far. Such an
    utterance ends after ``min_silence`` quiet seconds, rather than
    ``silence``, once its transcript does not trail off on a word like "and".

    With barge-in on, blocks captured while zrb speaks are held to the bar
    over its voice (`UtteranceCutter`). *on_barge_in_dropped* is called when
    an utterance reported to *on_barge_in* ends without being yielded (too
    short to keep), so what it paused can resume.

    Audio keeps arriving while the caller handles an utterance (a slow
    transcription), and is kept, since the user may already be saying the
    next thing; but only the newest ``max_backlog`` seconds of it (``0``: no
    limit). When older audio is dropped, any utterance in progress is
    dropped with it rather than spliced across the gap.

    A caller that stops early must close this — `contextlib.aclosing` — or the
    microphone stays open until the generator is finalized.
    """
    np, sd = import_audio()
    source = _create_microphone_source(config, sd, get_block_seconds(config))
    blocks = BlockHandler(
        np,
        config,
        BlockReports(on_state, on_barge_in, on_barge_in_dropped),
        UtteranceStreamer(np, create_stream, on_partial, on_partial_over_zrb),
    )
    await source.open()
    try:
        async with aclosing(
            _read_utterances(source, blocks, should_listen, keep_partial)
        ) as utterances:
            async for utterance in utterances:
                yield utterance
    finally:
        await blocks.close()


async def _read_utterances(
    source: MicrophoneSource,
    blocks: BlockHandler,
    should_listen: Callable[[], bool],
    keep_partial: bool,
) -> AsyncGenerator[Utterance, None]:
    try:
        while should_listen():
            captured = await source.read()
            if captured is None:
                continue
            utterance = await blocks.handle(captured)
            if utterance is not None:
                yield utterance
    finally:
        await source.close()
    if keep_partial:
        utterance = await blocks.flush(time.monotonic())
        if utterance is not None:
            yield utterance


async def record(
    should_record: Callable[[], bool], config: DictationConfig | None = None
) -> bytes:
    """Everything the default microphone hears while *should_record* holds,
    as 16-bit PCM, pauses included; for a button held down to talk.

    With *config*, its ``device`` is the microphone, and with its echo
    cancellation on, zrb's voice is taken out as `listen` does; without one,
    PortAudio's default microphone records as it is.
    """
    np, sd = import_audio()
    loop = asyncio.get_running_loop()
    blocks: "asyncio.Queue[Any]" = asyncio.Queue()

    def on_audio(indata: Any, frames: int, time_info: Any, status: Any) -> None:
        loop.call_soon_threadsafe(blocks.put_nowait, indata.copy())

    recorded: list[Any] = []
    stream = await _open_recording_stream(sd, on_audio, config)
    try:
        while should_record():
            try:
                recorded.append(
                    await asyncio.wait_for(blocks.get(), _RECORD_POLL_SECONDS)
                )
            except asyncio.TimeoutError:
                continue
    finally:
        # Off the loop: stopping a stream can block it (see `close_microphone`).
        await close_microphone(stream.close, "the microphone")
    if not recorded:
        return b""
    return to_pcm(np, recorded)


def _create_microphone_source(
    config: DictationConfig, sd: Any, block_seconds: float
) -> MicrophoneSource:
    loop = asyncio.get_running_loop()
    backlog = Backlog(to_blocks(config.max_backlog, block_seconds))
    overflow = OverflowReport()
    is_echo_cancelled = is_echo_cancel_usable(config)
    open_stream = partial(
        open_microphone,
        sd,
        _create_audio_callback(loop, backlog, overflow),
        device=config.device or None,
        is_echo_cancelled=is_echo_cancelled,
        blocksize=int(SAMPLE_RATE * block_seconds),
    )
    watcher = _create_device_watcher(sd, config, is_echo_cancelled)
    return MicrophoneSource(open_stream, backlog, overflow, watcher, block_seconds * 5)


def _create_audio_callback(
    loop: asyncio.AbstractEventLoop, backlog: Backlog, overflow: OverflowReport
) -> Callable[[Any, int, Any, Any], None]:
    def on_audio(indata: Any, frames: int, time_info: Any, status: Any) -> None:
        overflow.note_overflow(status)
        # Check at capture; queued blocks may be processed after zrb starts speaking.
        captured = CapturedBlock(indata.copy(), is_speaking(), time.monotonic())
        loop.call_soon_threadsafe(backlog.append, captured)

    return on_audio


def _create_device_watcher(
    sd: Any, config: DictationConfig, is_echo_cancelled: bool
) -> DeviceWatcher | None:
    """The device list is watched only while PortAudio opens its own default,
    and not for the echo-cancelled microphone: a microphone named in the
    setting does not move for a speaker being plugged in, and macOS voice
    processing has its own relation to the devices (it stops on a route
    change, which `MicrophoneSource` reopens from). Nor for the page's
    microphone, which is another machine's: what moves here says nothing
    about it."""
    if config.device or is_echo_cancelled or is_page_voice_selected():
        return None
    return DeviceWatcher(sd, DEVICE_WATCH_SECONDS)


async def _open_recording_stream(
    sd: Any, on_audio: Callable[..., None], config: DictationConfig | None
) -> Any:
    if config is None:
        return await open_microphone(sd, on_audio)
    return await open_microphone(
        sd,
        on_audio,
        device=config.device or None,
        is_echo_cancelled=is_echo_cancel_usable(config),
        blocksize=int(SAMPLE_RATE * get_block_seconds(config)),
    )
