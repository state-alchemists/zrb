"""`enable_speech`: read replies, tool approvals and questions aloud.

Everything is spoken by one background thread per session, in order, so a hook
only queues text and returns. Of a speech-enabled reply, the `spoken` field is
read in full; a legacy `<spoken>` block is still read on replay.
"""

from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING, Any

from zrb.config.config import CFG
from zrb.llm.capabilities.hook.contracts.interface import HookContext, HookResult
from zrb.llm.capabilities.hook.contracts.types import HookEvent
from zrb.llm.contracts.shared.ambient_state import get_current_reply_emotion
from zrb.llm.contracts.shared.feature_config import (
    STRUCTURED_REPLY_GETTER,
    current_session_key,
    get_session_ui,
    replace_feature_sessions,
    replace_registration,
)
from zrb.llm.contracts.shared.prompt_text import get_prompt
from zrb.llm.contracts.util.spoken import split_spoken
from zrb.llm.presentation.speech.chunker import SpeechChunker
from zrb.llm.presentation.speech.config import SpeechConfig
from zrb.llm.presentation.speech.narration import (
    describe_tool_call,
    is_answered_since,
)
from zrb.llm.presentation.speech.player import IsStale, Speaker, is_speaking
from zrb.llm.presentation.speech.progress import ProgressNarrator, SpeechClock
from zrb.llm.presentation.speech.repair import (
    SpeechRepairer,
    SpeechRepairError,
    repair_for_speech,
)
from zrb.llm.presentation.speech.reply_notice import ReplyNotice
from zrb.llm.presentation.speech.session_hooks import HookBinding, SessionHooks
from zrb.llm.presentation.speech.session_registry import SessionRegistry
from zrb.llm.presentation.speech.session_wiring import (
    create_registrations,
    create_speech_commands,
    create_structured_reply_getter,
)
from zrb.llm.presentation.speech.streamed_reply import StreamedReply
from zrb.llm.presentation.speech.text import clean_for_speech, without_blockquotes
from zrb.llm.presentation.speech.volume import apply_volume_argument

if TYPE_CHECKING:
    from zrb.llm.capabilities.hook.manager import HookManager
    from zrb.llm.orchestration.custom_command.any_custom_command import AnyCustomCommand
    from zrb.llm.orchestration.task.chat.task import LLMChatTask
    from zrb.llm.orchestration.task.llm_task import LLMTask
    from zrb.llm.presentation.ui.base.ui import BaseUI

logger = logging.getLogger(__name__)

_QUESTION_NOTIFICATIONS = ("elicitation_dialog",)
# The names the `LLM_HOOKS` allowlist knows speech's hooks by.
_HOOK_NAMES = ("handle_stop", "handle_permission_request", "handle_notification")
# Every live `SpeechSession` by the chat session it speaks for, so dictation can
# silence the right one when the user talks over it.
_speech_sessions: "SessionRegistry[SpeechSession]" = SessionRegistry()


def enable_speech(
    task: "LLMTask | LLMChatTask", config: SpeechConfig | None = None
) -> None:
    """Speak *task*'s replies, approvals and questions, from the start of a
    session when ``enabled``. On an `LLMChatTask`, also add the command that
    switches speech on and off during a session. Calling it again replaces the
    earlier call.

    Speech rides on the hook subsystem, so the `HOOKS_ENABLED` setting off
    silences it; a warning says so at session start.
    """
    sessions = replace_feature_sessions(
        task,
        "speech",
        lambda: SpeechSession((config or SpeechConfig()).resolve()),
        lambda session: session.close(),
    )
    setattr(task, STRUCTURED_REPLY_GETTER, create_structured_reply_getter(sessions))
    replace_registration(task, "speech", create_registrations(task, sessions))
    # Keyed by name, so enabling speech again replaces it.
    task.prompt_manager.add_live_context(
        "speech", lambda ctx: sessions.get().create_live_context()
    )


def pause_speech(session_key: str | None = None) -> None:
    """Hold what the chat session *session_key* (default: the one asking) is
    saying, for a user who may have started talking over it: `resume_speech`
    carries on, `interrupt_speech` drops it. A sentence that cannot pause
    (a player program plays it) is stopped, and the rest held as usual, so
    `resume_speech` carries on with the next sentence."""
    _speech_sessions.for_each(session_key, lambda session: session.speaker.pause())


def resume_speech(session_key: str | None = None) -> None:
    """Carry on after `pause_speech`: what was heard was not the user."""
    _speech_sessions.for_each(session_key, lambda session: session.speaker.resume())


def interrupt_speech(session_key: str | None = None) -> None:
    """Stop what the chat session *session_key* (default: the one asking) is
    saying and drop what it has queued, for a user who started talking over
    it. Speech after this is spoken as usual."""
    _speech_sessions.for_each(session_key, lambda session: session.interrupt())


class SpeechSession:
    """The speaker and the hooks feeding it, for one resolved *config*."""

    def __init__(self, config: SpeechConfig) -> None:
        self._config = config
        self._events = {event.strip().lower() for event in config.events or []}
        # A task given a `hook_manager` shares it between sessions; each
        # session's hooks then see every session's events.
        self._session_key = current_session_key()
        _speech_sessions.add(self._session_key, self)
        self._hooks = SessionHooks()
        self.speaker = Speaker(config)
        self.speaker.is_enabled = bool(config.enabled)
        self._clock = SpeechClock()
        # Bumped whenever what is pending stops mattering: an interrupt, or a
        # newer reply than a repair still being waited for.
        self._generation = 0
        self._notice = ReplyNotice(bool(config.block_notice_enabled))
        # One repair at a time: a repair that outlived its deadline keeps its
        # thread until the model answers, and a second beside it is how one
        # stuck provider fills the executor everything else shares.
        self._repairer = SpeechRepairer()
        self.streamed_reply = StreamedReply(
            self._say_reply_part, max_chars=config.chunk_max_chars
        )
        self.progress = ProgressNarrator(
            self._say_progress,
            self._seconds_since_said,
            config.progress_interval or 0,
            silent_tools=config.progress_silent_tools,
            phrases=config.progress_phrases,
        )
        _warn_of_silenced_speech()

    def register_hooks(self, manager: "HookManager") -> None:
        """Add this session's hooks to *manager*, taking out any it added to
        that manager before: a task holding one `HookManager` across runs has
        every factory re-applied on each run."""
        self._hooks.replace(manager, self._create_hook_bindings())

    def unregister_hooks(self, manager: "HookManager") -> None:
        """Take this session's hooks back out of *manager*."""
        self._hooks.remove(manager)

    def close(self) -> None:
        """Take the hooks back out and stop the speaker. A repair still being
        waited for is dropped when it answers."""
        self._generation += 1
        self._hooks.remove_all()
        self.speaker.close()
        _speech_sessions.discard(self._session_key, self)

    def interrupt(self) -> None:
        """Stop speaking now and say nothing more of the response being
        written; `interrupt_speech`."""
        self._generation += 1
        self.speaker.interrupt()
        self.streamed_reply.mute_response()

    def create_commands(self) -> "list[AnyCustomCommand]":
        return create_speech_commands(self._config, self.toggle, self.change_volume)

    def change_volume(self, kwargs: dict[str, str], ui: "BaseUI | None") -> str:
        """Set the volume to the level a number names, move it by the number of
        signs given, or report it.

        `15` is fifteen percent and `+++` is three steps up, one step being a
        percentage point; a level is held inside 0-200%. Silence is a level like
        any other, so `-` at 0 stays there rather than wrapping.
        """
        return apply_volume_argument(self.speaker, (kwargs.get("level") or "").strip())

    def toggle(self, kwargs: dict[str, str], ui: "BaseUI | None") -> str:
        self.speaker.is_enabled = not self.speaker.is_enabled
        if self.speaker.is_enabled:
            self.speaker.restart_backends()
        else:
            self._generation += 1
            self.speaker.clear()
            self.streamed_reply.reset()
            # Nothing more is heard until speech comes back, so a reply that
            # already missed its block is not the next turn's business.
            self._notice.clear()
        return f"🔊 Speech {'on' if self.speaker.is_enabled else 'off'}"

    def create_live_context(self) -> str:
        """Tell the model its reply is heard, while it is: a reply written to
        be read aloud opens with the answer instead of a table.

        While speech is on the reply is the three-field answer — `spoken`,
        `body`, `emotion` — so there is no marker for the model to forget. The
        notice belongs to a Stop that arrives with no such fields: a plain text
        turn, or a prose reply the run could not cut a line from. A structured
        reply whose `spoken` was empty is logged instead, since silence and a
        forgotten line read the same from here."""
        if not (
            self.speaker.is_enabled and CFG.HOOKS_ENABLED and "reply" in self._events
        ):
            return ""
        context = get_prompt("speech_structured")
        if self._notice.text:
            return context + "\n\n" + self._notice.text
        return context

    def handle_stream_event(self, event: Any) -> None:
        """Speak the reply's sentences as they stream, when ``stream`` is on,
        and announce a tool call that starts after a silence, with
        ``progress``. Only the main run's events arrive: a sub-agent's run
        has no stream observers."""
        if not self.speaker.is_enabled:
            return
        # The reply first: text flushed at a tool call's start counts as
        # speech, so the call is not announced on top of it.
        if self.is_streaming_reply and "reply" in self._events:
            self.streamed_reply.handle_event(event)
        if "progress" in self._events:
            self.progress.handle_event(event)

    def warm_up(self) -> None:
        """Load the voice now instead of at the first sentence, if speech
        is on."""
        if self.speaker.is_enabled:
            self.speaker.warm_up()

    async def handle_stop(self, context: HookContext) -> HookResult:
        """Speak the reply, but not a sub-agent's: only the main turn is for
        the user. A streamed reply only needs its last words spoken; one
        cancelled (Esc, a barge-in: the payload names a ``reason``) is not
        finished at all.

        Also drops the progress lines the turn still has queued, which is why a
        `progress`-only session gets this hook even though it speaks no reply."""
        event_data = context.event_data if isinstance(context.event_data, dict) else {}
        if not self._is_own_session() or event_data.get("nested_run"):
            return HookResult(success=True)
        self._begin_turn()
        if event_data.get("reason"):
            self._handle_cancelled_stop()
            return HookResult(success=True)
        if "reply" not in self._events:
            return HookResult(success=True)
        structured = self._speak_structured_reply(
            event_data, shown_reply=context.last_assistant_message
        )
        if structured is not None:
            self._note_body_cut_line(event_data)
            return structured
        await self._speak_unstructured_reply(context.last_assistant_message, event_data)
        return HookResult(success=True)

    async def handle_permission_request(self, context: HookContext) -> HookResult:
        """Speak the approval request, unless it is answered first."""
        if self._is_own_session():
            self._say(
                describe_tool_call(
                    context.tool_name,
                    context.tool_input,
                    message=self._config.approval_message,
                    target_keys=self._config.approval_target_keys,
                    target_max_chars=self._config.approval_target_max_chars,
                    actions=self._config.approval_actions,
                ),
                is_stale=is_answered_since(get_session_ui(), time.monotonic()),
            )
        return HookResult(success=True)

    async def handle_notification(self, context: HookContext) -> HookResult:
        if (
            self._is_own_session()
            and context.notification_type in _QUESTION_NOTIFICATIONS
        ):
            question = clean_for_speech(context.message or "")
            # The prompt appears after this hook, so the staleness check dates
            # the request now: the UI dates the one it asks next, and either
            # way of answering it resolves the same future.
            self._say(
                question or self._config.question_message or "",
                is_stale=is_answered_since(get_session_ui(), time.monotonic()),
            )
        return HookResult(success=True)

    @property
    def is_streaming_reply(self) -> bool:
        """Whether the reply is spoken a sentence at a time as it is written."""
        return bool(self._config.stream)

    @property
    def has_reply_event(self) -> bool:
        """Whether replies are among the events this session speaks."""
        return "reply" in self._events

    def say_reply(self, reply: str) -> None:
        """Speak *reply*'s `<spoken>` block, or all of it when it opens none.

        Cleaned and in full: nothing shortens a reply for the ear. A reply that
        opened no block is what `_say_repaired` is for, or, when that fails,
        this whole read."""
        self._generation += 1
        spoken, _shown = split_spoken(reply)
        if spoken is not None and not spoken.strip():
            # The model said nothing is to be read aloud, which is not the same
            # as saying nothing about what is.
            return
        text = clean_for_speech(
            without_blockquotes(reply) if spoken is None else spoken
        )
        self._say(text, voice=self._get_voice(get_current_reply_emotion()))

    def _create_hook_bindings(self) -> list[HookBinding]:
        bindings: list[HookBinding] = []
        # A `progress`-only session needs the Stop hook too: it is where a
        # turn's still-queued progress lines are invalidated.
        if "reply" in self._events or "progress" in self._events:
            bindings.append((self.handle_stop, [HookEvent.STOP]))
        if "approval" in self._events:
            bindings.append(
                (self.handle_permission_request, [HookEvent.PERMISSION_REQUEST])
            )
        if "question" in self._events:
            bindings.append((self.handle_notification, [HookEvent.NOTIFICATION]))
        return bindings

    def _is_own_session(self) -> bool:
        return current_session_key() == self._session_key

    def _begin_turn(self) -> None:
        self.progress.reset()
        # This turn's reply replaces the last one, whether or not it has
        # anything to say, and a repair still being waited for belongs to an
        # earlier turn: the generation is what it is measured against.
        self._notice.reset()
        self._generation += 1

    def _handle_cancelled_stop(self) -> None:
        if "reply" in self._events:
            self.streamed_reply.reset()
        self.speaker.interrupt()

    def _speak_structured_reply(
        self, event_data: dict, shown_reply: str | None = None
    ) -> HookResult | None:
        """Speak the voice turn's fields, or return None for a legacy reply."""
        spoken = event_data.get("spoken")
        if not isinstance(spoken, str):
            return None
        if not self.speaker.is_enabled:
            # `/speech` may be switched off while the reply is being written;
            # the payload was built before the toggle, so read the live state.
            return HookResult(success=True)
        if not spoken.strip():
            self._log_unspoken_reply(event_data, shown_reply)
        if event_data.get("spoken_from_body") and self._has_streamed_reply_been_said():
            # A prose answer the stream has already claimed: the user talked
            # over it, so it is not read now either.
            return HookResult(success=True)
        if self.is_streaming_reply:
            self.streamed_reply.reset()
        self._say_structured(spoken, str(event_data.get("emotion") or ""))
        return HookResult(success=True)

    def _log_unspoken_reply(self, event_data: dict, shown_reply: str | None) -> None:
        # Silence the model asked for and a line it forgot look the same from
        # here; writing it down is what lets the miss rate be counted.
        shown = (
            shown_reply
            if shown_reply is not None
            else str(event_data.get("output") or "")
        )
        logger.info(
            "The reply named no line for the ear: "
            f"{len(shown)} characters are shown and nothing is said."
        )

    def _has_streamed_reply_been_said(self) -> bool:
        """Whether the stream read this reply aloud, after flushing what it held."""
        if not self.is_streaming_reply:
            return False
        self.streamed_reply.flush()
        has_claimed = self.streamed_reply.has_claimed_turn
        self.streamed_reply.reset()
        return has_claimed

    def _say_structured(self, spoken: str, emotion: str) -> None:
        """Speak the structured reply's own line, in the tone it named, a
        sentence at a time: the voice starts on the first sentence, and the
        avatar's caption steps with it instead of holding the whole line."""
        text = clean_for_speech(spoken)
        if not text:
            return
        self._say_sentences(
            text, voice=self._get_voice(emotion or get_current_reply_emotion())
        )

    def _say_sentences(self, text: str, voice: str = "") -> None:
        """Say *text* one sentence at a time, cut where the reply's own stream
        would cut it, so a reply written as a field sounds the way one written
        as prose does. Each queued line is one clip: made whole before its
        first word is heard, and captioned whole."""
        max_chars = self._config.chunk_max_chars
        chunker = (
            SpeechChunker() if max_chars is None else SpeechChunker(max_chars=max_chars)
        )
        chunks = [*chunker.feed(text), *chunker.flush()]
        logger.debug(f"Speech queued: {len(chunks)} clip(s), {len(text)} characters")
        for chunk in chunks:
            self._say(chunk, voice=voice)

    def _note_body_cut_line(self, event_data: dict) -> None:
        if self.speaker.is_enabled:
            self._notice.note_unsent_result(event_data)

    async def _speak_unstructured_reply(
        self, reply: str | None, event_data: dict
    ) -> None:
        if reply and self.speaker.is_enabled:
            self._notice.note_reply(reply)
            self._note_body_cut_line(event_data)
        if self.is_streaming_reply:
            self.streamed_reply.flush()
            has_claimed_turn = self.streamed_reply.has_claimed_turn
            self.streamed_reply.reset()
            if has_claimed_turn:
                return
        if not reply:
            return
        if self._notice.is_line_missing:
            await self._say_repaired(reply)
        else:
            self.say_reply(reply)

    async def _say_repaired(self, reply: str) -> None:
        """Speak the line the ear should have had, for a reply that marked none.

        Without it the reply would be read whole, tables and commands included.
        A newer reply arriving during the wait makes this one stale, and a
        barge-in is the same case: a stale one is dropped whether the model
        answered or failed, so a failure never resurrects words the listener
        has already moved past.
        """
        if not self._config.repair_enabled:
            self.say_reply(reply)
            return
        generation = self._generation
        try:
            spoken, emotion = await self._repair_line(reply)
        except SpeechRepairError as exc:
            if self._generation == generation:
                logger.warning(f"Reading the reply whole, not repaired: {exc}")
                self.say_reply(reply)
            return
        if self._generation == generation:
            self._say(
                spoken, voice=self._get_voice(emotion or get_current_reply_emotion())
            )

    async def _repair_line(self, reply: str) -> tuple[str, str]:
        """The repaired line, cleaned, and its emotion.

        Raises `SpeechRepairError` when the model failed or its line cleans away
        to nothing (a table, a fence, a bare URL): the reply is read whole
        rather than the ear being given silence."""
        repaired = await repair_for_speech(
            reply,
            model=self._config.repair_model or None,
            timeout=self._config.repair_timeout or 0,
            repairer=self._repairer,
        )
        spoken = clean_for_speech(repaired.spoken)
        if not spoken:
            raise SpeechRepairError(
                "the repaired line was nothing a voice can say, so the reply "
                "is read whole instead"
            )
        return spoken, repaired.emotion

    def _say(self, text: str, is_stale: IsStale = None, voice: str = "") -> None:
        self._clock.mark()
        self.speaker.say(text, is_stale=is_stale, voice=voice)

    def _say_progress(self, text: str, is_stale: IsStale) -> None:
        """Queue a tool call's narration, to be heard to its end.

        A line whose tool finishes while it is being said is not cut: a sentence
        chopped in the middle is worse than one heard a second late. One that
        has not started yet is still dropped, so a queue never catches up on
        narration that no longer matters.
        """
        self._clock.mark()
        self.speaker.say(text, is_stale=is_stale, cut_when_stale=False)

    def _say_reply_part(self, text: str) -> None:
        self._say(text, voice=self._get_voice(get_current_reply_emotion()))

    def _seconds_since_said(self) -> float:
        if is_speaking(self._config.lock_file or None):
            return 0.0
        return self._clock.seconds_since_said()

    def _get_voice(self, emotion: str | None) -> str:
        """The voice for *emotion*; empty means the configured voice."""
        return (self._config.emotion_voices or {}).get(emotion or "", "")


def _warn_of_silenced_speech() -> None:
    if not CFG.HOOKS_ENABLED:
        logger.warning(
            "Speech is delivered by the hook subsystem, which is off "
            f"({CFG.ENV_PREFIX}_HOOKS_ENABLED), so nothing will be spoken."
        )
    hidden = set(_HOOK_NAMES) - set(CFG.LLM_HOOKS or _HOOK_NAMES)
    if hidden:
        logger.warning(
            f"The {CFG.ENV_PREFIX}_LLM_HOOKS allowlist leaves out speech's hooks "
            f"({', '.join(sorted(hidden))}), so those events are not spoken."
        )
