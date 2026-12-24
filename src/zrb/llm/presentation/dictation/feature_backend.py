"""The parts of a dictation session that run a transcription backend.

Closing a backend that may belong to another event loop, and transcribing one
utterance in a race against hands-free being switched off.
"""

from __future__ import annotations

import asyncio
import logging

from zrb.llm.contracts.util.teardown import close_quietly
from zrb.llm.presentation.dictation.backend.any_dictation_backend import (
    AnyDictationBackend,
)
from zrb.llm.presentation.dictation.cutter import Utterance

# Logs under the feature's own name, so one logger setting covers the whole session.
logger = logging.getLogger("zrb.llm.presentation.dictation.feature")

# Holds each scheduled close so the loop does not drop it before it finishes.
_pending_closes: "set[asyncio.Task[None]]" = set()


def close_backend(backend: AnyDictationBackend) -> None:
    """Release *backend* without blocking teardown; close Pipecat workers on
    their owner loop when running."""
    here = _get_running_loop()
    owner = backend.owner_loop
    if owner is not None and owner is not here:
        _close_on_owner_loop(owner, backend)
    elif here is not None:
        _schedule_close(here, backend)
    else:
        asyncio.run(close_quietly(backend.aclose, "the dictation backend"))


async def transcribe_or_drop(
    backend: AnyDictationBackend,
    utterance: Utterance,
    hands_free_off: asyncio.Event,
) -> str | None:
    """The text of *utterance*, or None when *hands_free_off* is set first."""
    if utterance.stream is not None:
        coroutine = utterance.stream.finish()
    else:
        coroutine = backend.transcribe_speech(utterance.audio)
    transcribing = asyncio.ensure_future(coroutine)
    switched_off = asyncio.ensure_future(hands_free_off.wait())
    is_finished = False
    try:
        await asyncio.wait(
            {transcribing, switched_off}, return_when=asyncio.FIRST_COMPLETED
        )
        if not transcribing.done():
            return None
        text = (await transcribing).strip()
        is_finished = True
        return text
    finally:
        for task in (transcribing, switched_off):
            if not task.done():
                task.cancel()
        if utterance.stream is not None and not is_finished:
            await close_quietly(utterance.stream.close, "a transcription stream")


def _get_running_loop() -> asyncio.AbstractEventLoop | None:
    try:
        return asyncio.get_running_loop()
    except RuntimeError:
        return None


def _close_on_owner_loop(
    owner: asyncio.AbstractEventLoop, backend: AnyDictationBackend
) -> None:
    if not owner.is_running():
        _release_backend(backend)
        return
    try:
        owner.call_soon_threadsafe(lambda: _schedule_close(owner, backend))
    except RuntimeError:
        _release_backend(backend)


def _schedule_close(
    loop: asyncio.AbstractEventLoop, backend: AnyDictationBackend
) -> None:
    task = loop.create_task(close_quietly(backend.aclose, "the dictation backend"))
    _pending_closes.add(task)
    task.add_done_callback(_pending_closes.discard)


def _release_backend(backend: AnyDictationBackend) -> None:
    backend.release()
    logger.warning(
        "Could not stop the dictation backend: the loop it was built on is not "
        "running, so its worker cannot be cancelled; the backend released what "
        "it held"
    )
