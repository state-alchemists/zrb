"""Offline dictation with vosk; the model is downloaded on first use."""

from __future__ import annotations

import asyncio
import json
import os
import platform
from collections.abc import Callable
from typing import Any

from zrb.config.config import CFG
from zrb.llm.presentation.dictation.backend.any_dictation_backend import (
    AnyDictationBackend,
)
from zrb.llm.presentation.dictation.backend.any_transcription_stream import (
    AnyTranscriptionStream,
)
from zrb.llm.presentation.dictation.backend.vosk_model_download import (
    VoskDownloadLimits,
    download_vosk_model,
    get_vosk_cache_dir,
)
from zrb.util.async_thread import run_in_daemon

SAMPLE_RATE = 16000


class VoskDictationBackend(AnyDictationBackend):
    """Offline vosk backend; downloads *model_name* from *model_url* when missing.
    Hands-free drops transcripts below the average word *confidence* (0-1)."""

    def __init__(
        self,
        model_name: str = "vosk-model-small-en-us-0.15",
        model_url: str = "https://alphacephei.com/vosk/models",
        download_timeout: float | None = 120.0,
        max_download_mb: float | None = None,
        max_uncompressed_mb: float | None = None,
        max_file_mb: float | None = None,
        max_files: float | None = None,
        confidence: float | None = None,
    ) -> None:
        self._model_name = model_name
        self._model_url = model_url
        self._download_timeout = download_timeout
        self._limits = VoskDownloadLimits(
            max_download_mb, max_uncompressed_mb, max_file_mb, max_files
        )
        self._confidence = confidence or 0.0
        self._model: Any = None

    @property
    def name(self) -> str:
        return "vosk"

    @property
    def is_model_downloaded(self) -> bool:
        return get_vosk_model_dir(self._model_name) is not None

    async def prepare(self, report: Callable[[str], None]) -> None:
        if self._model is not None or self.is_model_downloaded:
            return
        report("Downloading the voice model...")
        await self._download()

    async def transcribe(self, audio: bytes) -> str:
        """Everything spoken in *audio*: push-to-talk submits this like typed
        text, so no word of it is dropped as doubtful."""
        return (await self._recognize(audio)).get("text", "")

    async def transcribe_speech(self, audio: bytes) -> str:
        """As `transcribe`, with a transcript vosk heard too faintly dropped:
        hands-free hears the room, and vosk scores what it makes out of noise
        low (*confidence*)."""
        result = await self._recognize(audio)
        if _is_heard_too_faintly(_word_confidences(result), self._confidence):
            return ""
        return result.get("text", "")

    async def create_stream(self) -> AnyTranscriptionStream:
        model = await self._get_model()
        return VoskTranscriptionStream(_create_recognizer(model), self._confidence)

    async def _recognize(self, audio: bytes) -> "dict[str, Any]":
        model = await self._get_model()

        def recognize() -> "dict[str, Any]":
            recognizer = _create_recognizer(model)
            if recognizer.AcceptWaveform(audio):
                return json.loads(recognizer.Result())
            return json.loads(recognizer.FinalResult())

        # Decoding takes long enough to freeze the chat UI on the event loop.
        return await run_in_daemon(recognize, name="zrb-vosk-recognizer")

    async def _get_model(self) -> Any:
        if self._model is not None:
            return self._model
        try:
            # lazy: heavy third-party
            from vosk import Model
        except ImportError:
            raise RuntimeError(_build_missing_vosk_message()) from None
        model_path = get_vosk_model_dir(self._model_name) or await self._download()
        try:
            self._model = await run_in_daemon(
                Model, model_path, name="zrb-vosk-model-loader"
            )
        except Exception as e:
            prefix = CFG.ENV_PREFIX
            raise RuntimeError(
                f"Vosk model not found at {model_path}: {e}\n"
                f"Manually download from {self._model_url} or configure\n"
                f"{prefix}_LLM_DICTATION_VOSK_MODEL_NAME / "
                f"{prefix}_LLM_DICTATION_VOSK_MODEL_URL."
            ) from e
        return self._model

    async def _download(self) -> str:
        return await download_vosk_model(
            self._model_name,
            self._model_url,
            self._download_timeout,
            self._limits,
        )


class VoskTranscriptionStream(AnyTranscriptionStream):
    """A vosk recognizer fed as the user speaks. vosk returns a finished
    phrase whenever it hears a pause inside the utterance; those are kept,
    and `partial` is them plus the phrase in progress. With *confidence_floor*
    set, `finish` drops a transcript whose words vosk heard too faintly on
    average — which is how it scores what it makes out of noise."""

    def __init__(self, recognizer: Any, confidence_floor: float = 0.0) -> None:
        self._recognizer = recognizer
        self._confidence_floor = confidence_floor
        self._phrases: list[str] = []
        # Every word's confidence, over all the phrases heard so far.
        self._confidences: list[float] = []
        self._in_progress = ""

    @property
    def partial(self) -> str:
        return " ".join([*self._phrases, self._in_progress]).strip()

    async def feed(self, audio: bytes) -> None:
        # Decoding takes long enough to freeze the chat UI on the event loop.
        await asyncio.to_thread(self._accept, audio)

    async def finish(self) -> str:
        final = await asyncio.to_thread(self._recognizer.FinalResult)
        self._in_progress = ""
        self._keep_phrase(json.loads(final))
        if _is_heard_too_faintly(self._confidences, self._confidence_floor):
            return ""
        return " ".join(phrase for phrase in self._phrases if phrase).strip()

    def _accept(self, audio: bytes) -> None:
        if self._recognizer.AcceptWaveform(audio):
            self._keep_phrase(json.loads(self._recognizer.Result()))
            self._in_progress = ""
        else:
            partial = json.loads(self._recognizer.PartialResult())
            self._in_progress = partial.get("partial", "")

    def _keep_phrase(self, payload: "dict[str, Any]") -> None:
        self._phrases.append(payload.get("text", ""))
        self._confidences.extend(_word_confidences(payload))


def get_vosk_model_dir(model_name: str) -> str | None:
    """Return path to an existing Vosk model, or None."""
    model_path = os.path.join(get_vosk_cache_dir(), model_name)
    if os.path.isdir(model_path):
        return model_path
    env_path = os.getenv("VOSK_MODEL_PATH")
    if env_path and os.path.isdir(env_path):
        return env_path
    return None


def _create_recognizer(model: Any) -> Any:
    # lazy: heavy third-party; after the model, which reports it missing
    from vosk import KaldiRecognizer

    recognizer = KaldiRecognizer(model, SAMPLE_RATE)
    # vosk omits per-word `conf` from its payload unless asked for it.
    recognizer.SetWords(True)
    return recognizer


def _word_confidences(payload: "dict[str, Any]") -> list[float]:
    """The confidence vosk reported for each word it heard, 0-1 each; none when
    it recognized no words at all."""
    return [float(word.get("conf", 0.0) or 0.0) for word in payload.get("result") or []]


def _is_heard_too_faintly(confidences: list[float], floor: float) -> bool:
    """Whether the words heard average below *floor*: vosk scores what it makes
    out of noise low, so a transcript can be there and still not be speech. No
    words at all, or no floor, is never too faint."""
    if floor <= 0 or not confidences:
        return False
    return sum(confidences) / len(confidences) < floor


def _build_missing_vosk_message() -> str:
    switch = f"{CFG.ENV_PREFIX}_LLM_DICTATION_BACKEND=openai|google"
    if platform.system() == "Darwin":
        return (
            "vosk is not installed or not compatible with this macOS version.\n"
            "  pip install vosk==0.3.44\n"
            f"Or use a different dictation backend:\n  {switch}"
        )
    return (
        "vosk is not installed.\n"
        "  pip install vosk sounddevice numpy\n"
        f"Or switch backends: {switch}"
    )
