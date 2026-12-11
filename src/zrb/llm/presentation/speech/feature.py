"""`enable_speech`: read replies, tool approvals and questions aloud.

Everything is spoken by one background thread per session, in order, so a hook
only queues text and returns. Of a speech-enabled reply, the `spoken` field is
read in full; a legacy `<spoken>` block is still read on replay. Either is read
in full.
"""

from __future__ import annotations

import logging
import time
import weakref
from collections.abc import AsyncIterator, Callable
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
from zrb.llm.orchestration.custom_command.action_command import ActionCommand
from zrb.llm.presentation.speech.chunker import SpeechChunker
from zrb.llm.presentation.speech.config import SpeechConfig
from zrb.llm.presentation.speech.player import IsStale, Speaker, is_speaking
from zrb.llm.presentation.speech.progress import (
    ProgressNarrator,
    SpeechClock,
    describe_purpose,
)
from zrb.llm.presentation.speech.repair import (
    SpeechRepairer,
    SpeechRepairError,
    repair_for_speech,
)
from zrb.llm.presentation.speech.streamed_reply import StreamedReply
from zrb.llm.presentation.speech.text import (
    clean_for_speech,
    fill_template,
    match_tool_phrase,
    needs_spoken_block,
    without_blockquotes,
)

if TYPE_CHECKING:
    from zrb.llm.capabilities.hook.manager import HookManager
    from zrb.llm.orchestration.custom_command.any_custom_command import AnyCustomCommand
    from zrb.llm.orchestration.task.chat.task import LLMChatTask
    from zrb.llm.orchestration.task.llm_task import LLMTask
    from zrb.llm.presentation.ui.any_ui import AnyUI
    from zrb.llm.presentation.ui.base.ui import BaseUI

logger = logging.getLogger(__name__)

_QUESTION_NOTIFICATIONS = ("elicitation_dialog",)
# The names the `LLM_HOOKS` allowlist knows speech's hooks by.
_HOOK_NAMES = ("handle_stop", "handle_permission_request", "handle_notification")
# What one `+` or `-` moves the speech volume by, in percentage points.
_VOLUME_STEP_PERCENT = 10
# What the model is told the turn after it gave the ear no line. It states the
# omission and the rule, and nothing about what was heard: a reply can be
# repaired, cut by a barge-in or muted between being written and being
# listened to, and a notice that names a delivery would be wrong in some of those.
_MISSED_LINE_NOTICE = (
    "Your last reply did not end with a line for the ear. While speech is on, "
    "the answer is the `final_result` call: write the line they hear in "
    "`spoken`, and keep the detail in `body`."
)
# What the model is told when the turn asked for the output call and the reply
# came back as text. The fields may be there, written out where nothing reads
# them, so the notice names the call and its two parameters: a model told only
# about a missing `spoken` writes one into the same text again.
_UNSENT_RESULT_NOTICE = (
    "Your last reply answered in text where this turn asked for the "
    "`final_result` call. Call the tool: `spoken` is the line they hear, and "
    "`body` is the detail."
)


def _volume_delta(argument: str) -> int | None:
    """The percentage points *argument* asks for, or ``None`` if it asks nothing.

    `+++` is three steps up and `--` two down: the count is the amount. Mixed
    signs (`+-`) ask for opposite things at once, so they are read as a typo
    rather than as a request.
    """
    if not argument:
        return None
    sign = argument[0]
    if sign not in "+-" or argument != sign * len(argument):
        return None
    step = _VOLUME_STEP_PERCENT * len(argument)
    return step if sign == "+" else -step


def _volume_level(argument: str) -> int | None:
    """The level *argument* names outright, or ``None`` when it names none.

    `15` and `15%` both ask for fifteen percent. Digits are read only when they
    are the whole argument: `-15` is neither a bare number nor a run of signs, so
    it is refused rather than read as a level named from below.
    """
    text = argument.strip().removesuffix("%").strip()
    if not text.isdecimal():
        return None
    return int(text)


def _volume_reply(speaker: "Speaker") -> str:
    """The level, and where it cannot apply, why.

    A player program plays at its own volume: zrb never sees those samples, so
    reporting a level without saying so would promise something the next
    sentence does not do.
    """
    if speaker.is_playing_in_process:
        return f"🔊 Volume {speaker.volume}%"
    return f"🔊 Volume {speaker.volume}% (a player program keeps its own volume)"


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

    # Read when the agent is built, not when speech is enabled: the built-in
    # chat registers speech during import, and the session may be switched on
    # or off later. Speech on means the three-field answer; a delegated task
    # has no getter, so its answer stays text.
    def is_structured_speech_reply_enabled() -> bool:
        session = sessions.get()
        return bool(
            CFG.HOOKS_ENABLED and session.speaker.is_enabled and session.has_reply_event
        )

    setattr(
        task,
        STRUCTURED_REPLY_GETTER,
        is_structured_speech_reply_enabled,
    )

    def register_hooks(manager: "HookManager") -> None:
        sessions.get().register_hooks(manager)

    def create_commands() -> "list[AnyCustomCommand]":
        return sessions.get().create_commands()

    def observe_stream(event: Any) -> None:
        sessions.get().handle_stream_event(event)

    async def warm_up() -> AsyncIterator[None]:
        # Run as a trigger: triggers start after the UI captures output, and
        # loading a voice prints.
        sessions.get().warm_up()
        return
        yield

    registrations: list[tuple[str, Any]] = [
        ("append_hook_factory", register_hooks),
        ("append_stream_observer", observe_stream),
    ]
    # Only `LLMChatTask` takes custom commands and triggers; `LLMTask` has none.
    if callable(getattr(task, "append_custom_command", None)):
        registrations.append(("append_custom_command", create_commands))
    if callable(getattr(task, "append_trigger", None)):
        registrations.append(("append_trigger", warm_up))
    replace_registration(task, "speech", registrations)
    # Keyed by name, so enabling speech again replaces it.
    task.prompt_manager.add_live_context(
        "speech", lambda ctx: sessions.get().create_live_context()
    )


# Every live `SpeechSession`, by the chat session it speaks for, so dictation
# can silence the right one when the user talks over it.
_speech_sessions: "dict[str, weakref.WeakSet[SpeechSession]]" = {}


def pause_speech(session_key: str | None = None) -> None:
    """Hold what the chat session *session_key* (default: the one asking) is
    saying, for a user who may have started talking over it: `resume_speech`
    carries on, `interrupt_speech` drops it. A sentence that cannot pause
    (a player program plays it) is stopped, and the rest held as usual, so
    `resume_speech` carries on with the next sentence."""
    _for_each_session(session_key, lambda session: session.speaker.pause())


def resume_speech(session_key: str | None = None) -> None:
    """Carry on after `pause_speech`: what was heard was not the user."""
    _for_each_session(session_key, lambda session: session.speaker.resume())


def _for_each_session(
    session_key: str | None, act: Callable[["SpeechSession"], None]
) -> None:
    key = current_session_key() if session_key is None else session_key
    for session in list(_speech_sessions.get(key, ())):
        try:
            act(session)
        except Exception as exc:
            logger.warning(f"Speech control failed: {exc}")


def interrupt_speech(session_key: str | None = None) -> None:
    """Stop what the chat session *session_key* (default: the one asking) is
    saying and drop what it has queued, for a user who started talking over
    it. Speech after this is spoken as usual."""
    _for_each_session(session_key, lambda session: session.interrupt())


class SpeechSession:
    """The speaker and the hooks feeding it, for one resolved *config*."""

    def __init__(self, config: SpeechConfig) -> None:
        self._config = config
        self._events = {event.strip().lower() for event in config.events or []}
        # A task given a `hook_manager` shares it between sessions; each
        # session's hooks then see every session's events.
        self._session_key = current_session_key()
        _speech_sessions.setdefault(self._session_key, weakref.WeakSet()).add(self)
        # The bound methods handed to each manager, so they can be taken back
        # out: `remove_hook` matches on identity, and a bound method is a new
        # object on every attribute read.
        self._hooks: (
            "weakref.WeakKeyDictionary[HookManager, list[tuple[Any, list[HookEvent]]]]"
        ) = weakref.WeakKeyDictionary()
        self.speaker = Speaker(config)
        self.speaker.is_enabled = bool(config.enabled)
        self._clock = SpeechClock()
        # Bumped whenever what is pending stops mattering: an interrupt, or a
        # newer reply than a repair still being waited for.
        self._generation = 0
        # The notice the last reply earned, empty when it left the ear a line.
        self._missed_notice = ""
        # The same, before the notice's switch is consulted: the repair has its
        # own, so one being off must not reach the other.
        self._wanting_block = False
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

    def register_hooks(self, manager: "HookManager") -> None:
        """Add this session's hooks to *manager*, taking out any it added to
        that manager before.

        A task holding one `HookManager` across runs has every factory
        re-applied on each run, so registering has to be idempotent or the
        second run would speak every reply twice.
        """
        self.unregister_hooks(manager)
        hooks: list[tuple[Any, list[HookEvent]]] = []
        if "reply" in self._events or "progress" in self._events:
            # A `progress`-only session needs this hook too: it is where a
            # turn's still-queued progress lines are invalidated, and a session
            # can narrate tool calls without ever speaking the reply.
            hooks.append((self.handle_stop, [HookEvent.STOP]))
        if "approval" in self._events:
            hooks.append(
                (self.handle_permission_request, [HookEvent.PERMISSION_REQUEST])
            )
        if "question" in self._events:
            hooks.append((self.handle_notification, [HookEvent.NOTIFICATION]))
        for hook, events in hooks:
            # The Stop hook goes ahead of the rest. It only queues a line and returns, while
            # what can follow it is a judge: the finish-nudge reads the turn with a
            # fresh-context model call, and on 2026-12-05 one took seven to forty seconds per
            # turn after the answer was already on screen. At equal priority the list is the
            # run order, so the ear waits for nothing on that account -- it says the answer the
            # screen is showing. A Stop hook that blocks the turn is answered by the
            # continuation, which queues behind this line exactly as it prints below the one on
            # screen.
            if HookEvent.STOP in events:
                manager.add_hook(hook, events=events, index=0)
            else:
                manager.add_hook(hook, events=events)
        self._hooks[manager] = hooks

    def unregister_hooks(self, manager: "HookManager") -> None:
        """Take this session's hooks back out of *manager*."""
        for hook, _ in self._hooks.pop(manager, []):
            manager.remove_hook(hook)

    def close(self) -> None:
        """Take the hooks back out and stop the speaker. A repair still being
        waited for is dropped when it answers."""
        self._generation += 1
        for manager in list(self._hooks):
            self.unregister_hooks(manager)
        self.speaker.close()
        sessions = _speech_sessions.get(self._session_key)
        if sessions is not None:
            sessions.discard(self)
            if not sessions:
                _speech_sessions.pop(self._session_key, None)

    def interrupt(self) -> None:
        """Stop speaking now and say nothing more of the response being
        written; `interrupt_speech`."""
        self._generation += 1
        self.speaker.interrupt()
        self.streamed_reply.mute_response()

    def create_commands(self) -> "list[AnyCustomCommand]":
        commands: "list[AnyCustomCommand]" = [
            ActionCommand(
                command,
                self.toggle,
                description="Switch speech on or off",
                can_run_while_thinking=True,
            )
            for command in self._config.commands or []
        ]
        commands.extend(
            ActionCommand(
                command,
                self.change_volume,
                args=["level"],
                description=(
                    "Change the voice's volume: `15` sets it to fifteen percent, "
                    "+++ raises three steps, -- lowers two, and no argument "
                    "reports the level"
                ),
                can_run_while_thinking=True,
            )
            for command in CFG.LLM_UI_COMMAND_VOLUME
        )
        return commands

    def change_volume(self, kwargs: dict[str, str], ui: "BaseUI | None") -> str:
        """Set the volume to the level a number names, move it by the number of
        signs given, or report it.

        `15` is fifteen percent and `+++` is three steps up, one step being a
        percentage point; a level is held inside 0-200%. Silence is a level like
        any other, so `-` at 0 stays there rather than wrapping.
        """
        argument = (kwargs.get("level") or "").strip()
        level = _volume_level(argument)
        delta = _volume_delta(argument)
        if argument and level is None and delta is None:
            return (
                "  Give a level as a number (`15` for fifteen percent), or a run "
                "of + or -: `+++` raises three steps, `--` lowers two"
            )
        if level is not None:
            self.speaker.set_volume(level)
        elif delta is not None:
            self.speaker.set_volume(self.speaker.volume + delta)
        return _volume_reply(self.speaker)

    def toggle(self, kwargs: dict[str, str], ui: "BaseUI | None") -> str:
        self.speaker.is_enabled = not self.speaker.is_enabled
        if not self.speaker.is_enabled:
            self._generation += 1
            self.speaker.clear()
            self.streamed_reply.reset()
            # Nothing more is heard until speech comes back, so a reply that
            # already missed its block is not the next turn's business.
            self._missed_notice = ""
        else:
            self.speaker.restart_backends()
        return f"🔊 Speech {'on' if self.speaker.is_enabled else 'off'}"

    def create_live_context(self) -> str:
        """Tell the model its reply is heard, while it is: a reply written to
        be read aloud opens with the answer instead of a table.

        While speech is on the reply is the three-field answer — `spoken`,
        `body`, `emotion` — so there is no marker for the model to forget. The
        notice below belongs to a Stop that arrives with no such fields: a
        plain text turn, or a prose reply the run could not cut a line from. It
        speaks in their terms because that is the shape the next answer takes.
        A structured reply whose `spoken` was empty is logged and counted
        instead, since silence and a forgotten line read the same from here."""
        if self.speaker.is_enabled and CFG.HOOKS_ENABLED and "reply" in self._events:
            context = get_prompt("speech_structured")
            if self._missed_notice:
                return context + "\n\n" + self._missed_notice
            return context
        return ""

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

    def _say(self, text: str, is_stale: IsStale = None, voice: str = "") -> None:
        # Through `self.speaker` at call time, so a speaker replaced later is
        # the one that speaks.
        self._clock.mark()
        self.speaker.say(text, is_stale=is_stale, voice=voice)

    def _say_progress(self, text: str, is_stale: IsStale) -> None:
        """Queue a tool call's narration, to be heard to its end.

        A line whose tool finishes while it is being said is not cut: the tool
        finishing says nothing about the line, and a sentence chopped in the
        middle is worse than one heard a second late. One that has not started
        yet is still dropped — the speaker checks before it plays — so a queue
        never catches up on narration that no longer matters.
        """
        self._clock.mark()
        self.speaker.say(text, is_stale=is_stale, cut_when_stale=False)

    def _say_reply_part(self, text: str) -> None:
        self._say(text, voice=self._get_voice(get_current_reply_emotion()))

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
        """Say *text* one sentence at a time, cleaned by the chunker.

        Each queued line is one clip: it is made whole before its first word is
        heard, and captioned whole. Cut where the reply's own stream would cut
        it — the same length limit — so a reply written as a field sounds the way
        one written as prose does.
        """
        max_chars = self._config.chunk_max_chars
        chunker = (
            SpeechChunker() if max_chars is None else SpeechChunker(max_chars=max_chars)
        )
        chunks = [*chunker.feed(text), *chunker.flush()]
        logger.debug(f"Speech queued: {len(chunks)} clip(s), {len(text)} characters")
        for chunk in chunks:
            self._say(chunk, voice=voice)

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
            # Silence the model asked for and a line it forgot look the same
            # from here, and one that is never written down cannot be counted:
            # this is the denominator the ADR's miss rate needs.
            shown = (
                shown_reply
                if shown_reply is not None
                else str(event_data.get("output") or "")
            )
            logger.info(
                "The reply named no line for the ear: "
                f"{len(shown)} characters are shown and nothing is said."
            )
        if event_data.get("spoken_from_body") and self._has_streamed_reply_been_said():
            # A prose answer, and the stream has already claimed the turn: the
            # user talked over it, so it is not read now either. Its `spoken` is
            # that answer's opening, cut down to a line.
            return HookResult(success=True)
        if self.is_streaming_reply:
            self.streamed_reply.reset()
        self._say_structured(spoken, str(event_data.get("emotion") or ""))
        return HookResult(success=True)

    def _has_streamed_reply_been_said(self) -> bool:
        """Whether the stream read this reply aloud, after flushing what it held."""
        if not self.is_streaming_reply:
            return False
        self.streamed_reply.flush()
        has_claimed = self.streamed_reply.has_claimed_turn
        self.streamed_reply.reset()
        return has_claimed

    def _get_voice(self, emotion: str | None) -> str:
        """The voice for *emotion*; empty means the configured voice."""
        return (self._config.emotion_voices or {}).get(emotion or "", "")

    def _seconds_since_said(self) -> float:
        if is_speaking(self._config.lock_file or None):
            return 0.0
        return self._clock.seconds_since_said()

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
        self.progress.reset()
        # This turn's reply replaces the last one, whether or not it has
        # anything to say: a note left over from an older turn would be about a
        # reply that is no longer the last one.
        self._missed_notice = ""
        self._wanting_block = False
        # A repair still being waited for belongs to an earlier turn, whatever
        # this one goes on to say; this is the generation it is measured against.
        self._generation += 1
        if event_data.get("reason"):
            if "reply" in self._events:
                # Cancelled: stop the sentence playing too, not only the queue.
                self.streamed_reply.reset()
            # Whatever was being said belongs to the cancelled turn, and with
            # only `progress` on that is a progress line, not a reply.
            self.speaker.interrupt()
            return HookResult(success=True)
        if "reply" not in self._events:
            # Nothing to say here: a queued progress line is already stale.
            return HookResult(success=True)
        structured = self._speak_structured_reply(
            event_data, shown_reply=context.last_assistant_message
        )
        if structured is not None:
            self._note_body_cut_line(event_data)
            return structured
        reply = context.last_assistant_message
        if reply and self.speaker.is_enabled:
            self._note_reply(reply)
            # A text answer whose body held no prose — a table, a fenced block —
            # has no line for the run to cut, so it reaches this branch instead of
            # the structured one. The notice is still about the call: the reply
            # came back as text where the turn asked for it, whatever the shape
            # of the text. Called after `_note_reply` because it owns the notice
            # when the run marked the answer, and leaves `_wanting_block` alone so
            # a reply nothing can read still gets its repair.
            self._note_body_cut_line(event_data)
        if self.is_streaming_reply:
            self.streamed_reply.flush()
            has_claimed_turn = self.streamed_reply.has_claimed_turn
            self.streamed_reply.reset()
            if has_claimed_turn:
                return HookResult(success=True)
        if reply:
            if self._wanting_block:
                await self._say_repaired(reply)
            else:
                self.say_reply(reply)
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
            # The prompt appears after this hook, so `asked_at` has to be taken
            # now: the UI dates the request it asks next, and either way of
            # answering it — a highlighted option or a typed one — resolves the
            # same future, which is what this watches.
            self._say(
                question or self._config.question_message or "",
                is_stale=is_answered_since(get_session_ui(), time.monotonic()),
            )
        return HookResult(success=True)

    def _is_own_session(self) -> bool:
        return current_session_key() == self._session_key

    @property
    def is_streaming_reply(self) -> bool:
        """Whether the reply is spoken a sentence at a time as it is written."""
        return bool(self._config.stream)

    @property
    def has_reply_event(self) -> bool:
        """Whether replies are among the events this session speaks."""
        return "reply" in self._events

    async def _say_repaired(self, reply: str) -> None:
        """Speak the line the ear should have had, for a reply that marked none.

        That reply would otherwise be read whole — its tables, paths and
        commands along with its prose — because the fallback for a missing block
        is never silence. The small model is asked once, here, with the reply as
        its only input, so a slow or absent model costs the listener a pause and
        then what would have happened anyway. A newer reply arriving during the
        wait makes this one stale, and a barge-in is the same case: the fallback
        is about *this* reply, so a stale one is dropped whether the model
        answered or failed.

        The line is cleaned before it is accepted, not after. One that cleans
        away to nothing — a table, a fence, a bare URL — is a repair that failed,
        and the reply is read whole rather than the ear being given silence.
        """
        if not self._config.repair_enabled:
            self.say_reply(reply)
            return
        generation = self._generation
        try:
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
        except SpeechRepairError as exc:
            # The model was asked about a reply that may no longer be the last
            # one, so the fallback has to look at that too: a failure must not
            # resurrect words the listener has already moved past.
            if self._generation != generation:
                return
            logger.warning(f"Reading the reply whole, not repaired: {exc}")
            self.say_reply(reply)
            return
        if self._generation != generation:
            return
        self._say(
            spoken,
            voice=self._get_voice(repaired.emotion or get_current_reply_emotion()),
        )

    def say_reply(self, reply: str) -> None:
        """Speak *reply*'s `<spoken>` block, or all of it when it opens none.

        Cleaned and in full: nothing shortens a reply for the ear. The block is
        the line the listener was meant to hear, and a reply that opened none is
        what `_say_repaired` is for — or, when that fails, this whole read."""
        self._generation += 1
        spoken, _shown = split_spoken(reply)
        if spoken is not None and not spoken.strip():
            # A block with nothing in it: the model said nothing is to be read
            # aloud, which is not the same as saying nothing about what is.
            return
        text = clean_for_speech(
            without_blockquotes(reply) if spoken is None else spoken
        )
        self._say(text, voice=self._get_voice(get_current_reply_emotion()))

    def _note_body_cut_line(self, event_data: dict) -> None:
        """Carry the notice for a reply whose line the run cut from its body.

        A voice turn that answers in prose is wrapped in the three fields before
        this hook sees it: the run cuts the ear's line from the body, so the Stop
        arrives with `spoken` filled and `_note_reply` is never reached. The line
        exists, but the model wrote none, and the answer it owed — the call — is
        what the notice names.

        `spoken_from_body` is the run's own record of that: it is set in the one
        branch that takes a string where the shape was asked for, so nothing here
        has to read the text to know how the reply arrived.
        """
        if not self.speaker.is_enabled or not event_data.get("spoken_from_body"):
            return
        if not self._config.block_notice_enabled:
            return
        self._missed_notice = _UNSENT_RESULT_NOTICE
        shown = str(event_data.get("output") or "")
        logger.warning(
            "The turn asked for the final_result call and the reply came back "
            f"as text; the answer is shown ({len(shown)} characters)."
        )

    def _note_reply(self, reply: str) -> None:
        """Record whether *reply* left anything for the ear, and log it.

        The caller checks that speech is on first: a reply nobody hears has no
        ear to write for. ``_wanting_block`` is kept apart from the notice,
        because speaking for a missed line has its own switch: one is a line in
        the next request, the other is what this turn is heard as. A notice
        switched off also clears one already standing, so turning it off is not
        a promise about the next turn.
        """
        self._wanting_block = needs_spoken_block(reply)
        self._missed_notice = ""
        if not self._config.block_notice_enabled:
            return
        if self._wanting_block:
            self._missed_notice = _MISSED_LINE_NOTICE
            logger.warning(
                f"The reply did not end with a line for the ear ({len(reply)} characters)."
            )


def is_answered_since(ui: "AnyUI | None", asked_at: float) -> Callable[[], bool]:
    """Whether a prompt *ui* showed at or after *asked_at* has been answered.
    The hook fires just before its prompt appears, so an older prompt
    answered meanwhile does not count; no UI, or one that cannot say when its
    prompts appeared, never reads as answered.
    """

    def is_answered() -> bool:
        return ui is not None and ui.input.is_prompt_answered_since(asked_at)

    return is_answered


def describe_tool_call(
    tool: str | None,
    args: dict[str, Any] | str | None,
    message: str | None = None,
    target_keys: list[str] | None = None,
    target_max_chars: int | None = None,
    actions: dict[str, str] | None = None,
) -> str:
    """A spoken approval request, from *message* with ``{action}`` (the
    first of *actions* whose pattern matches *tool*, else the tool's name)
    and ``{target}`` (the call's own ``purpose`` when it gives one, else the
    first of *target_keys* among *args*, cut to *target_max_chars*). *args* is
    the call's arguments, which a hook holds either as a dict or as the JSON
    string a provider streamed. A template, not a model call: the user is
    waiting on it. Each left ``None`` is read from `CFG.LLM_SPEECH_APPROVAL_*`."""
    if message is None:
        message = CFG.LLM_SPEECH_APPROVAL_MESSAGE
    if target_keys is None:
        target_keys = CFG.LLM_SPEECH_APPROVAL_TARGET_KEYS
    if target_max_chars is None:
        target_max_chars = CFG.LLM_SPEECH_APPROVAL_TARGET_MAX_CHARS
    if actions is None:
        actions = CFG.LLM_SPEECH_APPROVAL_ACTIONS
    action = match_tool_phrase(tool, actions)
    if action is None:
        action = tool or ""
    target = _spoken_target(args, target_keys, target_max_chars)
    return fill_template(message, action=action, target=target)


def _spoken_target(
    args: dict[str, object] | str | None, target_keys: list[str], max_chars: int
) -> str:
    """``{target}``'s value: a space and what the call is for, cut to
    *max_chars* — the call's own ``purpose`` when it gives one, else the first
    of *target_keys* its arguments hold. Empty for a call that names neither,
    and for a template that leaves the target out altogether (``max_chars`` of
    ``0``), which the purpose does not override."""
    if max_chars <= 0:
        return ""
    value = describe_purpose(args)
    if value is None:
        # Arguments a provider streamed as unparseable JSON stay a string, and
        # name no key to read a target from.
        arguments = args if isinstance(args, dict) else {}
        for key in target_keys:
            candidate = arguments.get(key)
            if isinstance(candidate, str) and candidate.strip():
                value = candidate.strip()
                break
    if not value:
        return ""
    return " " + value[:max_chars]
