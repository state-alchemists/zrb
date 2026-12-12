"""Process-wide PortAudio stream lifecycle, default-output tracking, and recovery.

PortAudio caches devices at initialization and terminates open streams from its
own atexit handler. On macOS, CoreAudio deadlocks if two threads stop a stream
simultaneously or if the HAL mutex wedges during open/stop. This module tracks
open streams, bounds open and stop calls, writes off a wedged device for the
process, and reinitializes PortAudio when the system default output changes.
"""

from __future__ import annotations

import functools
import logging
import threading
from collections.abc import Callable
from types import ModuleType
from typing import TYPE_CHECKING, Any

from zrb.llm.contracts.util.audio_devices import (
    read_portaudio_default_output,
    read_system_default_output,
)
from zrb.llm.contracts.util.portaudio_exit import guard_portaudio_exit
from zrb.llm.presentation.page_transport import get_page_transport

if TYPE_CHECKING:
    from zrb.llm.presentation.speech.any_output_stream import AnyOutputStream

logger = logging.getLogger(__name__)

# Counts constructed-but-unclosed streams so exit handling can wait before
# PortAudio terminates.
_streams_changed = threading.Condition()
_open_streams = 0

# Set once an open or stop hits its deadline; CoreAudio cannot un-wedge within
# this process, so later utterances bypass the device until restart.
_device_wedged = False
_device_wedged_lock = threading.Lock()

# System default output remembered when PortAudio was last aligned with it.
_default_output: str | None = None


@functools.cache
def is_available() -> bool:
    """Whether speech can play in process: numpy and sounddevice import, or —
    where the voice is the page's — numpy alone, since nothing here opens a
    device. Asked once per process; `is_available.cache_clear()` asks again."""
    try:
        if get_page_transport() is not None:
            import_numpy()
        else:
            import_audio()
    except (ImportError, OSError):
        return False
    return True


def has_open_streams() -> bool:
    """Whether an output stream is still open: playing, or being stopped."""
    with _streams_changed:
        return _open_streams > 0


def wait_for_streams_to_close(timeout: float) -> None:
    """Wait up to *timeout* seconds for every output stream to be stopped and
    closed; `has_open_streams` says whether any is left. Call it once playback
    has been told to stop and before the process lets PortAudio terminate."""
    with _streams_changed:
        _streams_changed.wait_for(lambda: _open_streams == 0, timeout)


def record_stream_opened() -> None:
    """Increment the count of open output streams."""
    global _open_streams
    with _streams_changed:
        _open_streams += 1


def record_stream_closed() -> None:
    """Decrement the count of open output streams and wake waiters."""
    global _open_streams
    with _streams_changed:
        _open_streams -= 1
        _streams_changed.notify_all()


def is_device_wedged() -> bool:
    """Whether the audio service has been written off in this process: a stop or
    an open never came back, so the device is not tried again and every sentence
    is said by a player program."""
    with _device_wedged_lock:
        return _device_wedged


def mark_device_wedged(reason: Exception) -> None:
    """Write off the in-process audio device for the rest of this process."""
    global _device_wedged
    with _device_wedged_lock:
        if _device_wedged:
            return
        _device_wedged = True
    logger.warning(
        f"Giving up on the audio device for this session ({reason}): the audio "
        "service is wedged, so a player program says every sentence from here. "
        "A restart brings the device back."
    )


def reset_device_wedged() -> None:
    """Clear the wedged-device flag (used to isolate process-wide state in tests)."""
    global _device_wedged
    with _device_wedged_lock:
        _device_wedged = False


def reset_default_output() -> None:
    """Forget the remembered default output device name."""
    global _default_output
    _default_output = None


def guard_exit_handler() -> None:
    """Keep sounddevice's exit handler from holding the process; see
    `guard_portaudio_exit`."""
    try:
        _, sd = import_audio()
    except (ImportError, OSError):
        return
    guard_portaudio_exit(sd)


def reinitialize_portaudio(sd: object) -> None:
    """Reinitialize PortAudio so it rescans devices and the default output.

    Skipped while any output stream is open (reinitializing stops all active
    PortAudio streams) or when *sd* does not expose `_terminate`/`_initialize`.
    """
    global _default_output
    terminate = getattr(sd, "_terminate", None)
    initialize = getattr(sd, "_initialize", None)
    if terminate is None or initialize is None:
        return
    with _streams_changed:
        if _open_streams:
            return
    terminate()
    initialize()
    _default_output = read_system_default_output(sd)


def sync_default_output(sd: object) -> None:
    """Reinitialize PortAudio when the system default output moved away from
    PortAudio's cached default.

    Remembers the observed system default so a naming mismatch that survives a
    restart is only retried once.
    """
    global _default_output
    name = read_system_default_output(sd)
    if name is None or name == _default_output:
        return
    if read_portaudio_default_output(sd) != name:
        reinitialize_portaudio(sd)
        return
    _default_output = name


def open_stream_with_timeout(
    open_stream: Callable[[], AnyOutputStream], timeout: float
) -> AnyOutputStream:
    """Run *open_stream* on a worker thread with a *timeout* deadline.

    `Pa_OpenStream` can block indefinitely on CoreAudio's HAL mutex while the
    speech lock is held. On timeout the device is marked wedged and any stream
    that arrives later is closed on a cleanup thread.
    """
    if is_device_wedged():
        raise TimeoutError(
            "the audio device was given up on in this session (the audio "
            "service is wedged); a player program says the sentence"
        )
    done = threading.Event()
    captured = _Captured()
    opened: list[AnyOutputStream] = []

    def run() -> None:
        try:
            with captured:
                opened.append(open_stream())
        finally:
            done.set()

    threading.Thread(target=run, name="zrb-speech-open", daemon=True).start()
    if done.wait(timeout):
        if captured.error is not None:
            raise captured.error
        return opened[0]
    threading.Thread(
        target=_close_late_stream,
        args=(done, captured, opened),
        name="zrb-speech-open-late",
        daemon=True,
    ).start()
    error = TimeoutError(
        "opening the output stream took over "
        f"{timeout:g} seconds; the audio service is stuck"
    )
    mark_device_wedged(error)
    raise error


def stop_stream_with_timeout(
    stop: Callable[[], object],
    close: Callable[[], object],
    timeout: float,
    on_timeout: Callable[[TimeoutError], None],
) -> None:
    """Stop and close a stream on a worker thread with a *timeout* deadline.

    On macOS, CoreAudio can deadlock during stop. The stream stays counted open
    until the worker thread actually finishes closing it; on timeout the exit
    handler is guarded, the device is marked wedged, and *on_timeout* is called.
    """
    done = threading.Event()
    captured = _Captured()

    def run() -> None:
        try:
            with captured:
                try:
                    stop()
                finally:
                    close()
        finally:
            record_stream_closed()
            done.set()

    threading.Thread(target=run, name="zrb-speech-stop", daemon=True).start()
    if not done.wait(timeout):
        error = TimeoutError(
            f"stopping the output stream took over {timeout} "
            "seconds; the audio service is stuck"
        )
        guard_exit_handler()
        mark_device_wedged(error)
        on_timeout(error)
    elif captured.error is not None:
        raise captured.error


def close_unplayed_stream(close: Callable[[], object]) -> None:
    """Close a constructed stream that never started playing."""
    try:
        close()
    finally:
        record_stream_closed()


def import_audio() -> tuple[ModuleType, Any]:
    """Import numpy and sounddevice lazily (zrb[voice] extras)."""
    # lazy: heavy third-party (numpy/sounddevice are zrb[voice] extras)
    import numpy as np
    import sounddevice as sd

    return np, sd


def import_numpy() -> ModuleType:
    """Import numpy alone when routing audio to a page speaker without PortAudio."""
    # lazy: heavy third-party (numpy is a zrb[voice] extra)
    import numpy as np

    return np


class _Captured:
    """Context manager that captures an exception to re-raise on another thread."""

    def __init__(self) -> None:
        self.error: BaseException | None = None

    def __enter__(self) -> _Captured:
        return self

    def __exit__(self, exc_type: object, exc: BaseException | None, tb: object) -> bool:
        self.error = exc
        return exc is not None


def _close_late_stream(
    done: threading.Event, captured: _Captured, opened: list[AnyOutputStream]
) -> None:
    """Close a stream that arrived after its open deadline expired."""
    done.wait()
    if captured.error is not None or not opened:
        return
    try:
        opened[0].close()
    finally:
        record_stream_closed()
