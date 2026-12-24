"""The tone detector of a dictation session and the load that readies it."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import TYPE_CHECKING

from zrb.llm.presentation.dictation.emotion import EmotionDetector, Tone
from zrb.llm.presentation.dictation.load_report import prepare_reported

if TYPE_CHECKING:
    from zrb.llm.presentation.ui.any_ui import AnyUI

# Logs under the feature's own name, so one logger setting covers the whole session.
logger = logging.getLogger("zrb.llm.presentation.dictation.feature")


class SessionEmotion:
    """An optional *detector*, loaded beside the transcriber and released with
    the session. Without one, every utterance has no tone."""

    def __init__(
        self,
        detector: EmotionDetector | None,
        get_output_ui: Callable[[], "AnyUI | None"],
    ) -> None:
        self._detector = detector
        self._get_output_ui = get_output_ui
        self._load: asyncio.Task[None] | None = None

    def hear(self, audio: bytes) -> "asyncio.Future[Tone | None]":
        """The tone of *audio*, as a future so it runs beside transcription."""
        if self._detector is None:
            done: asyncio.Future[Tone | None] = asyncio.Future()
            done.set_result(None)
            return done
        return asyncio.ensure_future(self._detector.hear(audio))

    def start_loading(self) -> None:
        detector = self._detector
        if detector is None or self._load is not None:
            return
        # Marked before scheduling so the first utterance does not block on load.
        detector.begin_loading()
        load = asyncio.ensure_future(self._prepare(detector))
        load.add_done_callback(_log_load_failure)
        self._load = load

    def close(self) -> None:
        load, self._load = self._load, None
        if load is not None and not load.done():
            load.cancel()
        detector, self._detector = self._detector, None
        if detector is not None:
            detector.close()

    async def _prepare(self, detector: EmotionDetector) -> None:
        await prepare_reported(
            "emotion model",
            detector.prepare,
            self._get_output_ui,
            lambda: detector.unavailable_reason,
        )


def _log_load_failure(load: "asyncio.Task[None]") -> None:
    if load.cancelled():
        return
    error = load.exception()
    if error is not None:
        logger.warning(f"Loading the emotion model failed: {error}")
