"""`enable_dictation`: speech-to-text input for chat sessions.

``ptt`` mode: the dictation command starts recording, and the same command
or a pause stops it; the transcript is submitted through the path a typed
message takes, so it queues as typed words do — with no change of delivery
policy for having been spoken. ``hands_free`` mode: the microphone stays open
and each utterance becomes a turn, or answers the approval or question being
asked; no key stands behind it, so it is delivered at the earliest safe model
request. The hands-free command switches between the two.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncGenerator
from contextlib import aclosing
from typing import TYPE_CHECKING

from zrb.config.config import CFG
from zrb.llm.contracts.shared.feature_config import (
    current_session_key,
    get_session_ui,
    replace_feature_sessions,
    replace_registration,
)
from zrb.llm.contracts.shared.input_source import DICTATION_INPUT
from zrb.llm.contracts.util.teardown import close_quietly
from zrb.llm.orchestration.custom_command.action_command import ActionCommand
from zrb.llm.presentation.dictation.backend.any_dictation_backend import (
    AnyDictationBackend,
)
from zrb.llm.presentation.dictation.backend.builtin import get_dictation_backend
from zrb.llm.presentation.dictation.barge_in import DictationBargeIn
from zrb.llm.presentation.dictation.command_filter import (
    DictationCommandFilter,
    is_pending_since,
    quote_for_badge,
)
from zrb.llm.presentation.dictation.config import DictationConfig
from zrb.llm.presentation.dictation.emotion import EmotionDetector, Tone
from zrb.llm.presentation.dictation.listen import MicState, Utterance, listen
from zrb.llm.presentation.dictation.load_report import prepare_reported, write_line
from zrb.llm.presentation.dictation.microphone import import_audio
from zrb.llm.presentation.speech.feature import (
    interrupt_speech,
    pause_speech,
    resume_speech,
)
from zrb.llm.presentation.ui.trigger import TriggerReply

if TYPE_CHECKING:
    from zrb.llm.orchestration.custom_command.any_custom_command import AnyCustomCommand
    from zrb.llm.orchestration.task.chat.task import LLMChatTask
    from zrb.llm.presentation.ui.any_ui import AnyUI
    from zrb.llm.presentation.ui.base.ui import BaseUI

logger = logging.getLogger(__name__)

HANDS_FREE = "hands_free"
BADGE_KEY = "dictation"
# Badge emoji are wide by default; variation-selector emoji may be counted as two
# columns by prompt_toolkit while terminals draw them one, causing overlap.
_LISTENING = "🎤 listening"
_MIC_STATE_BADGES = {
    MicState.HEARING: "👂 hearing you…",
    MicState.PAUSED: "🔇 mic paused while speaking",
}
_TRANSCRIBING = "📝 transcribing…"
_MAX_PARTIAL_CHARS = 40


def enable_dictation(
    chat: "LLMChatTask", config: DictationConfig | None = None
) -> None:
    """Add the dictation commands and the hands-free listener to *chat*'s
    sessions; empty command lists leave the commands out. The microphone opens
    only for a recording, or while hands-free is on. Calling it again replaces
    the earlier call."""
    sessions = replace_feature_sessions(
        chat,
        "dictation",
        lambda: DictationSession((config or DictationConfig()).resolve()),
        lambda session: session.close(),
    )

    def create_commands() -> "list[AnyCustomCommand]":
        return sessions.get().create_commands()

    async def hands_free() -> AsyncGenerator[TriggerReply, None]:
        async with aclosing(sessions.get().listen_hands_free()) as listener:
            async for reply in listener:
                yield reply

    replace_registration(
        chat,
        "dictation",
        [("append_custom_command", create_commands), ("append_trigger", hands_free)],
    )


class DictationSession:
    """Push-to-talk and hands-free state for one resolved *config*."""

    def __init__(self, config: DictationConfig) -> None:
        self._config = config
        self._emotion = (
            EmotionDetector(
                config.emotion_model,
                config.emotion_min_score,
                out_of_process=bool(config.emotion_out_of_process_enabled),
            )
            if config.detect_emotion_enabled
            else None
        )
        self._emotion_load: asyncio.Task[None] | None = None
        self._backend: AnyDictationBackend | None = None
        self._is_closed = False
        self._backend_close: asyncio.Task[None] | None = None
        self._stop_recording: asyncio.Event | None = None
        self._hands_free_off = asyncio.Event()
        self._ui: "AnyUI | None" = None
        self._resting_badge = self._listening_badge()
        self._filter = DictationCommandFilter(config)
        self._barge_in = DictationBargeIn(
            config,
            current_session_key(),
            get_ui=self._get_output_ui,
            get_resting_badge=lambda: self._resting_badge,
            set_resting_badge=self._rest,
            pause_speech=lambda key: pause_speech(key),
            resume_speech=lambda key: resume_speech(key),
            interrupt_speech=lambda key: interrupt_speech(key),
        )
        self.is_hands_free = (config.mode or "").strip().lower() == HANDS_FREE

    @property
    def backend(self) -> AnyDictationBackend:
        """The configured backend, built on first use so a misconfigured one
        fails only a session that uses dictation."""
        return self._get_backend()

    @backend.setter
    def backend(self, backend: AnyDictationBackend) -> None:
        self._backend = backend

    @property
    def is_recording(self) -> bool:
        return self._stop_recording is not None

    def close(self) -> None:
        """Switch hands-free off, release a recording in progress, and let the
        backend go."""
        self._is_closed = True
        self._barge_in.release()
        self.is_hands_free = False
        self._hands_free_off.set()
        if self._stop_recording is not None:
            self._stop_recording.set()
        self._close_backend()
        self._close_emotion()
        self._show(None)

    def create_commands(self) -> "list[AnyCustomCommand]":
        push_to_talk: "list[AnyCustomCommand]" = [
            ActionCommand(
                command,
                self.toggle_recording,
                description="Start or stop a voice recording",
                can_run_while_thinking=True,
            )
            for command in self._config.commands or []
        ]
        hands_free = [
            ActionCommand(
                command,
                self.toggle_hands_free,
                description="Switch hands-free voice input on or off",
                can_run_while_thinking=True,
            )
            for command in self._config.hands_free_commands or []
        ]
        return push_to_talk + hands_free

    def toggle_recording(self, kwargs: dict[str, str], ui: "BaseUI | None"):
        """Stop the recording in progress, else start one."""
        if self._stop_recording is not None:
            self._stop_recording.set()
            return "🎤 Stopping..."
        if ui is None:
            return "🎤 Recording needs an interactive chat session."
        if self.is_hands_free:
            commands = ", ".join(self._config.hands_free_commands or [])
            return f"🎤 Hands-free is on; switch it off first ({commands})."
        try:
            self._get_backend()
        except ValueError as e:
            return f"🎤 {e}"
        stop = asyncio.Event()
        self._stop_recording = stop
        recording = asyncio.ensure_future(
            self._record_into(ui, stop, asyncio.get_running_loop().time())
        )
        # A done callback also handles cancellation before the coroutine starts.
        recording.add_done_callback(lambda _: self._release_recording(stop))
        return recording

    def toggle_hands_free(self, kwargs: dict[str, str], ui: "BaseUI | None") -> str:
        if not self.is_hands_free:
            try:
                import_audio()
                self._get_backend()
            except (RuntimeError, ValueError) as e:
                return f"🎤 {e}"
            if ui is not None:
                self._ui = ui
        self.is_hands_free = not self.is_hands_free
        if self.is_hands_free:
            self._hands_free_off.clear()
        else:
            self._hands_free_off.set()
            self._barge_in.release()
            self._show(None)
        if self._stop_recording is not None:
            self._stop_recording.set()
        return f"🎤 Hands-free {'on' if self.is_hands_free else 'off'}"

    async def listen_hands_free(self) -> AsyncGenerator[TriggerReply, None]:
        """Yield one reply per utterance while hands-free is on, for the life
        of the session. Progress and failures go to the UI hands-free was last
        switched on from, else to the log."""
        while True:
            while not self.is_hands_free:
                await asyncio.sleep(0.2)
            try:
                await self._prepare_models(self.backend)
                self._warn_without_wake_words()
                self._rest(self._listening_badge())
                async with aclosing(self._replies()) as replies:
                    async for reply in replies:
                        yield reply
            except Exception as exc:
                self._barge_in.release()
                self._report(f"Hands-free dictation stopped: {exc}")
                self.is_hands_free = False
            finally:
                self._show(None)

    def _get_backend(self) -> AnyDictationBackend:
        if self._backend is None:
            if self._is_closed:
                raise RuntimeError(
                    "this dictation session has ended, so it builds no backend and "
                    "transcribes nothing more"
                )
            self._backend = get_dictation_backend(
                self._config.backend or "vosk", self._config
            )
        return self._backend

    def _close_emotion(self) -> None:
        load, self._emotion_load = self._emotion_load, None
        if load is not None and not load.done():
            load.cancel()
        emotion, self._emotion = self._emotion, None
        if emotion is not None:
            emotion.close()

    def _close_backend(self) -> None:
        """Release the backend without blocking teardown; close Pipecat workers
        on their owner loop when running."""
        backend, self._backend = self._backend, None
        if backend is None:
            return
        try:
            here = asyncio.get_running_loop()
        except RuntimeError:
            here = None
        owner = backend.owner_loop
        if owner is not None and owner is not here:
            if not owner.is_running():
                self._release_backend(backend)
                return
            try:
                owner.call_soon_threadsafe(
                    lambda: self._close_backend_on(owner, backend)
                )
            except RuntimeError:
                self._release_backend(backend)
            return
        if here is not None:
            self._close_backend_on(here, backend)
            return
        asyncio.run(close_quietly(backend.aclose, "the dictation backend"))

    def _release_backend(self, backend: AnyDictationBackend) -> None:
        backend.release()
        logger.warning(
            "Could not stop the dictation backend: the loop it was built on is not "
            "running, so its worker cannot be cancelled; the backend released what "
            "it held"
        )

    def _close_backend_on(
        self, loop: asyncio.AbstractEventLoop, backend: AnyDictationBackend
    ) -> None:
        self._backend_close = loop.create_task(
            close_quietly(backend.aclose, "the dictation backend")
        )

    def _release_recording(self, stop: asyncio.Event) -> None:
        if self._stop_recording is stop:
            self._stop_recording = None

    async def _record_into(
        self, ui: "BaseUI", stop: asyncio.Event, started_at: float
    ) -> str:
        backend = self.backend
        await prepare_reported(backend.name, backend.prepare, lambda: ui)
        commands = ", ".join(self._config.commands or [])
        try:
            self._show(f"🔴 recording… ({commands} or a pause to stop)", ui)
            audio = await self._record_one(stop)
            self._show(_TRANSCRIBING, ui)
            text = await self._transcribe_recording(backend, audio)
        finally:
            self._show(None, ui)
        if not text:
            return "🎤 Heard nothing."
        if ui.input.is_waiting_for_answer and is_pending_since(ui.input, started_at):
            ui.input.submit_answer(text)
            return "🎤 Transcribed and sent as the answer."
        ui.input.submit_message(text, DICTATION_INPUT)
        return "🎤 Transcribed and queued."

    async def _transcribe_recording(
        self, backend: AnyDictationBackend, audio: bytes
    ) -> str:
        if not audio or self._is_closed:
            return ""
        return (await backend.transcribe(audio)).strip()

    async def _prepare_models(self, backend: AnyDictationBackend) -> None:
        """Load the transcriber before opening the mic; load emotion beside it."""
        await prepare_reported(backend.name, backend.prepare, self._get_output_ui)
        self._start_emotion_load()

    def _start_emotion_load(self) -> None:
        emotion = self._emotion
        if emotion is None or self._emotion_load is not None:
            return
        # Marked before scheduling so the first utterance does not block on load.
        emotion.begin_loading()
        load = asyncio.ensure_future(self._prepare_emotion())
        load.add_done_callback(_log_emotion_load_failure)
        self._emotion_load = load

    async def _prepare_emotion(self) -> None:
        emotion = self._emotion
        if emotion is None:
            return
        await prepare_reported(
            "emotion model",
            emotion.prepare,
            self._get_output_ui,
            lambda: emotion.unavailable_reason,
        )

    async def _record_one(self, stop: asyncio.Event) -> bytes:
        def should_listen() -> bool:
            return not stop.is_set()

        async with aclosing(
            listen(self._config, should_listen, keep_partial=True)
        ) as mic:
            async for utterance in mic:
                return utterance.audio
            return b""

    async def _replies(self) -> AsyncGenerator[TriggerReply, None]:
        self._filter.reset_wake_window()
        async with aclosing(self._listen()) as mic:
            async for utterance in mic:
                self._show(_TRANSCRIBING)
                hearing = self._hear(utterance)
                try:
                    try:
                        text = await self._transcribe_or_drop(utterance)
                    except Exception as exc:
                        self._barge_in.release()
                        self._rest("❗ transcription failed · listening")
                        self._report(f"Hands-free transcription failed: {exc}")
                        continue
                    if text is None:
                        self._barge_in.release()
                        return
                    command = await self._to_command(utterance, text)
                    if command is not None:
                        yield self._filter.build_trigger_reply(
                            command, utterance, await hearing
                        )
                finally:
                    hearing.cancel()

    def _hear(self, utterance: Utterance) -> "asyncio.Future[Tone | None]":
        if self._emotion is None:
            done: asyncio.Future[Tone | None] = asyncio.Future()
            done.set_result(None)
            return done
        return asyncio.ensure_future(self._emotion.hear(utterance.audio))

    async def _listen(self) -> AsyncGenerator[Utterance, None]:
        backend = self.backend
        async with aclosing(
            listen(
                self._config,
                lambda: self.is_hands_free,
                on_state=self._show_mic_state,
                on_barge_in=self._barge_in.handle_barge_in,
                create_stream=backend.create_stream,
                on_partial=self._show_partial,
                on_partial_over_zrb=self._barge_in.set_partial_over_zrb,
                on_barge_in_dropped=self._barge_in.release,
            )
        ) as mic:
            async for utterance in mic:
                yield utterance

    async def _to_command(self, utterance: Utterance, text: str) -> str | None:
        noise_reason = self._filter.get_noise_rejection_reason(text)
        if noise_reason:
            self._barge_in.release()
            self._rest(f"🎤 ignored {quote_for_badge(text)} ({noise_reason})")
            return None
        command = self._filter.extract_command(utterance, text)
        is_interrupting = self._barge_in.is_interrupting(utterance)
        if command and is_interrupting:
            # Ask before the minimum count so the judge can catch one-word stops.
            if not await self._barge_in.should_send(utterance, command):
                return None
        if command:
            short_reason = self._filter.get_short_command_reason(
                command, is_interrupting, self._get_output_ui()
            )
            if short_reason:
                self._barge_in.release()
                self._rest(f"🎤 ignored {quote_for_badge(command)} ({short_reason})")
                return None
        self._barge_in.settle(utterance, command is not None)
        if not command:
            self._rest_without_command(utterance, text, command)
            return None
        self._filter.reset_wake_window()
        self._rest(f"🎤 heard {quote_for_badge(command)} · listening")
        return command

    def _rest_without_command(
        self, utterance: Utterance, text: str, command: str | None
    ) -> None:
        if not text:
            self._rest("🎤 didn't catch that · listening")
        elif command is None:
            self._rest(f"🎤 ignored {quote_for_badge(text)} (no wake word)")
        else:
            self._filter.arm_wake_window(utterance.ended_at)
            self._rest("🎤 go ahead…")

    def _show_partial(self, partial: str) -> None:
        if not partial:
            return
        self._show(f"👂 …{partial[-_MAX_PARTIAL_CHARS:]}")
        self._barge_in.handle_partial(partial)

    def _show_mic_state(self, state: MicState) -> None:
        self._show(_MIC_STATE_BADGES.get(state, self._resting_badge))

    def _listening_badge(self) -> str:
        service = self._named_service()
        if not service:
            return _LISTENING
        return f"{_LISTENING} · {service}"

    def _named_service(self) -> str:
        backend = self._config.backend
        if not isinstance(backend, str):
            return ""
        name = backend.strip().lower()
        return "" if name in ("", "vosk") else name

    def _rest(self, badge: str) -> None:
        self._resting_badge = badge
        self._show(badge)

    def _show(self, badge: str | None, ui: "AnyUI | None" = None) -> None:
        target = get_session_ui() or ui or self._ui
        if target is not None:
            target.display.set_status_badge(BADGE_KEY, badge)

    def _report(self, message: str) -> None:
        write_line(self._get_output_ui(), f"🎤 {message}")

    def _get_output_ui(self) -> "AnyUI | None":
        return get_session_ui() or self._ui

    def _warn_without_wake_words(self) -> None:
        if self._filter.wake_words:
            return
        self._report(
            "Hands-free takes everything it hears: set "
            f"{CFG.ENV_PREFIX}_LLM_DICTATION_WAKE_WORDS so only speech "
            "starting with a wake word counts, or a conversation in the room "
            "becomes a turn."
        )

    async def _transcribe_or_drop(self, utterance: Utterance) -> str | None:
        if self._is_closed:
            return None
        backend = self.backend
        if utterance.stream is not None:
            coroutine = utterance.stream.finish()
        else:
            coroutine = backend.transcribe_speech(utterance.audio)
        transcribing = asyncio.ensure_future(coroutine)
        switched_off = asyncio.ensure_future(self._hands_free_off.wait())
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


def _log_emotion_load_failure(load: "asyncio.Task[None]") -> None:
    if load.cancelled():
        return
    error = load.exception()
    if error is not None:
        logger.warning(f"Loading the emotion model failed: {error}")
