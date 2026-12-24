"""`enable_dictation`: speech-to-text input for chat sessions.

``on_demand`` mode: the dictation command starts recording, and the same command
or a pause stops it — or, given ``start``/``stop`` and a tap id, a page's tap and
its release start and stop exactly one recording; the transcript is submitted through the path a typed
message takes, so it queues as typed words do — with no change of delivery
policy for having been spoken. ``hands_free`` mode: the microphone stays open
and each utterance becomes a turn, or answers the approval or question being
asked; no key stands behind it, so it is delivered at the earliest safe model
request. The hands-free command switches between the two.
"""

from __future__ import annotations

import asyncio
import weakref
from collections import deque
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
from zrb.llm.presentation.dictation.emotion import EmotionDetector
from zrb.llm.presentation.dictation.feature_backend import (
    close_backend,
    transcribe_or_drop,
)
from zrb.llm.presentation.dictation.feature_badge import (
    MAX_PARTIAL_CHARS,
    MIC_STATE_BADGES,
    TRANSCRIBING,
    get_listening_badge,
)
from zrb.llm.presentation.dictation.feature_emotion import SessionEmotion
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

HANDS_FREE = "hands_free"
ON_DEMAND = "on_demand"
DICTATION_OFF = "off"
BADGE_KEY = "dictation"
START_RECORDING = "start"
STOP_RECORDING = "stop"
# How many taps stopped before their start arrived are remembered, so the late
# start is refused; a page has at most a few taps in flight.
MAX_STOPPED_TAPS = 32

# The live dictation session of each chat session, held weakly, so a page that
# holds the microphone can ask which way it is listening without a handle on
# the chat task.
_sessions_by_key: "weakref.WeakValueDictionary[str, DictationSession]" = (
    weakref.WeakValueDictionary()
)


def get_dictation_mode(session_key: str | None = None) -> str:
    """How the chat session *session_key* (default: the one asking) listens.

    `HANDS_FREE` while hands-free is on, `ON_DEMAND` while dictation is
    enabled and waits for its command, and `DICTATION_OFF` for a session with
    no dictation at all, or one that has ended. A recording in progress is
    still `ON_DEMAND`: what changes there is whether the microphone is open,
    which the microphone itself says.
    """
    key = current_session_key() if session_key is None else session_key
    session = _sessions_by_key.get(key)
    if session is None or session.is_closed:
        return DICTATION_OFF
    return HANDS_FREE if session.is_hands_free else ON_DEMAND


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
    """On-demand and hands-free state for one resolved *config*."""

    def __init__(self, config: DictationConfig) -> None:
        self._config = config
        self._emotion = SessionEmotion(
            (
                EmotionDetector(
                    config.emotion_model,
                    config.emotion_min_score,
                    out_of_process=bool(config.emotion_out_of_process_enabled),
                )
                if config.detect_emotion_enabled
                else None
            ),
            self._get_output_ui,
        )
        self._backend: AnyDictationBackend | None = None
        self._is_closed = False
        self._stop_recording: asyncio.Event | None = None
        self._stopped_taps: deque[str] = deque(maxlen=MAX_STOPPED_TAPS)
        # The taps that started or joined the recording in progress: a tap's
        # stop ends only a recording it is one of.
        self._recording_taps: set[str] = set()
        self._hands_free_off = asyncio.Event()
        self._ui: "AnyUI | None" = None
        self._resting_badge = get_listening_badge(self._config)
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
        _sessions_by_key[current_session_key()] = self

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

    @property
    def is_closed(self) -> bool:
        return self._is_closed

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
        self._emotion.close()
        self._show(None)

    def create_commands(self) -> "list[AnyCustomCommand]":
        on_demand: "list[AnyCustomCommand]" = [
            ActionCommand(
                command,
                self.toggle_recording,
                args=["action", "tap"],
                description=f"Start or stop a voice recording ({command} [start|stop])",
                can_run_while_thinking=True,
                complete_arg=_complete_recording_action,
                can_run_from_remote=True,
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
        return on_demand + hands_free

    def toggle_recording(self, kwargs: dict[str, str], ui: "BaseUI | None"):
        """Stop the recording in progress, else start one.

        ``start`` and ``stop`` do only that, for a caller that holds the
        microphone by a tap: ``start`` joins a recording already running, a
        tap's ``stop`` ends only a recording that tap started or joined, and a
        ``stop`` that arrives before its tap's ``start`` makes that start a
        no-op, so a page that let go early never leaves the microphone open.
        ``stop`` with no tap ends any recording, as the bare command does.
        """
        action = (kwargs.get("action") or "").strip().lower()
        tap = (kwargs.get("tap") or "").strip()
        if action == STOP_RECORDING:
            return self._stop_tap(tap)
        if action == START_RECORDING:
            if tap and tap in self._stopped_taps:
                self._stopped_taps.remove(tap)
                return "🎤 That tap already ended."
            if self._stop_recording is not None:
                self._join_recording(tap)
                return "🎤 Already recording."
            started = self._start_recording(ui)
            if not isinstance(started, str):
                self._join_recording(tap)
            return started
        if action:
            return f"🎤 Unknown action {action!r}; use start or stop."
        if self._stop_recording is not None:
            self._stop_recording.set()
            return "🎤 Stopping..."
        return self._start_recording(ui)

    def _join_recording(self, tap: str) -> None:
        if tap:
            self._recording_taps.add(tap)

    def _stop_tap(self, tap: str) -> str:
        is_ours = not tap or tap in self._recording_taps
        if self._stop_recording is not None and is_ours:
            self._stop_recording.set()
            return "🎤 Stopping..."
        if tap:
            self._stopped_taps.append(tap)
        return "🎤 Not recording."

    def _start_recording(self, ui: "BaseUI | None"):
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
                self._rest(get_listening_badge(self._config))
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

    def _close_backend(self) -> None:
        backend, self._backend = self._backend, None
        if backend is not None:
            close_backend(backend)

    def _release_recording(self, stop: asyncio.Event) -> None:
        if self._stop_recording is stop:
            self._stop_recording = None
            self._recording_taps.clear()

    async def _record_into(
        self, ui: "BaseUI", stop: asyncio.Event, started_at: float
    ) -> str:
        backend = self.backend
        await prepare_reported(backend.name, backend.prepare, lambda: ui)
        commands = ", ".join(self._config.commands or [])
        try:
            self._show(f"🔴 recording… ({commands} or a pause to stop)", ui)
            audio = await self._record_one(stop)
            self._show(TRANSCRIBING, ui)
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
        self._emotion.start_loading()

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
                self._show(TRANSCRIBING)
                hearing = self._emotion.hear(utterance.audio)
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
        self._show(f"👂 …{partial[-MAX_PARTIAL_CHARS:]}")
        self._barge_in.handle_partial(partial)

    def _show_mic_state(self, state: MicState) -> None:
        self._show(MIC_STATE_BADGES.get(state, self._resting_badge))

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
        return await transcribe_or_drop(self.backend, utterance, self._hands_free_off)


def _complete_recording_action(typed: str) -> list[str]:
    return [
        action
        for action in (START_RECORDING, STOP_RECORDING)
        if action.startswith(typed.lower())
    ]
