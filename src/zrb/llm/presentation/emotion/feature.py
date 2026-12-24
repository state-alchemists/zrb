"""`enable_emotion`: read the emotion of the user's prompt and the model's
reply, and fire the `Emotion` hook with each.

The model's emotion arrives by one of two paths. A text reply is asked to open
with an emoji; a capability (`reply.ReplyEmotion`) takes it out before anything
shows or keeps it, and fires it. A voice reply has no text part to read: it
names its tone in the `emotion` field, and this session fires it from the Stop
payload instead. Either way the tone lands as `current_reply_emotion`, which
speech and hooks read. The user's is the tone dictation heard the prompt said
in (`InputProvenance.tone`), which the model reads in the live context. A hook
passes both on, e.g. to an avatar.

The prompt's tone is read by a `UserPromptSubmit` hook, which runs on a pool
thread, so it waits for the reply's stream to start and fires from the run's
event loop, just before the reply's own.
"""

from __future__ import annotations

import weakref
from typing import TYPE_CHECKING

from zrb.llm.capabilities.hook.contracts.interface import HookContext, HookResult
from zrb.llm.capabilities.hook.contracts.types import HookEvent
from zrb.llm.capabilities.hook.manager import get_run_hook_manager
from zrb.llm.contracts.shared.ambient_state import (
    current_reply_emotion,
    get_input_provenance,
)
from zrb.llm.contracts.shared.feature_config import (
    has_structured_reply,
    replace_feature_sessions,
    replace_registration,
)
from zrb.llm.contracts.shared.prompt_text import get_prompt
from zrb.llm.presentation.emotion.config import EmotionConfig

if TYPE_CHECKING:
    from zrb.context.any_context import AnyContext
    from zrb.llm.capabilities.hook.manager import HookManager
    from zrb.llm.orchestration.task.chat.task import LLMChatTask
    from zrb.llm.presentation.emotion.reply import ReplyEmotion


def enable_emotion(task: "LLMChatTask", config: EmotionConfig | None = None) -> None:
    """Read the emotion of *task*'s prompts and replies, when ``enabled``,
    and fire the `Emotion` hook with each. Calling it again replaces the
    earlier call."""
    sessions = replace_feature_sessions(
        task,
        "emotion",
        lambda: EmotionSession((config or EmotionConfig()).resolve()),
        lambda session: session.close(),
    )

    def register_hooks(manager: "HookManager") -> None:
        sessions.get().register_hooks(manager)

    def create_capabilities(ctx: "AnyContext") -> "list[ReplyEmotion]":
        return sessions.get().create_capabilities()

    replace_registration(
        task,
        "emotion",
        [
            ("append_hook_factory", register_hooks),
            ("append_capability_factory", create_capabilities),
        ],
    )
    task.prompt_manager.add_live_context(
        "emotion",
        lambda ctx: sessions.get().create_live_context(has_structured_reply(task)),
    )


class EmotionSession:
    """One chat session's emotion state: its prompt hook and the user's tone
    waiting to fire."""

    def __init__(self, config: EmotionConfig) -> None:
        self.is_enabled = bool(config.enabled)
        # Bound once, so `remove_hook` gets the same object `add_hook` got.
        self._prompt_hook = self.handle_user_prompt_submit
        self._structured_hook = self.handle_structured_emotion
        self._managers: "weakref.WeakSet[HookManager]" = weakref.WeakSet()
        # The user's tone, stored by the prompt hook (on a pool thread) and
        # fired when the reply starts streaming (on the event loop).
        self._pending: list[tuple[str, str]] = []
        # Whether the next stream opens a turn. A turn is more than one run —
        # every round after a tool call is a run of its own — so only the first
        # stream of a turn clears the emotion the last one left.
        self._starts_turn = True

    def register_hooks(self, manager: "HookManager") -> None:
        """Add this session's two hooks to *manager*, once."""
        self.unregister_hooks(manager)
        if self.is_enabled:
            manager.add_hook(self._prompt_hook, events=[HookEvent.USER_PROMPT_SUBMIT])
            manager.add_hook(self._structured_hook, events=[HookEvent.STOP])
            self._managers.add(manager)

    def unregister_hooks(self, manager: "HookManager") -> None:
        """Take this session's hooks back out of *manager*."""
        if manager in self._managers:
            manager.remove_hook(self._prompt_hook)
            manager.remove_hook(self._structured_hook)
            self._managers.discard(manager)

    def close(self) -> None:
        for manager in list(self._managers):
            self.unregister_hooks(manager)

    def create_live_context(self, has_structured_reply: bool = False) -> str:
        """Ask the model for an emoji opening each reply, while enabled and
        while the reply is text.

        *has_structured_reply* says the turn answers with `spoken`, `body` and
        `emotion`. The tone is then a field the model fills, so this prompt
        would be a second rule for the same thing — and a structured reply has
        no text part for `ReplyEmotion` to take an emoji out of.
        """
        if not self.is_enabled or has_structured_reply:
            return ""
        return get_prompt("emotion_live")

    def create_capabilities(self) -> "list[ReplyEmotion]":
        """The capability that strips the emoji from this run's reply, or
        none while disabled."""
        if not self.is_enabled:
            return []
        # lazy: heavy third-party — the capability is a pydantic-ai class.
        from zrb.llm.presentation.emotion.reply import ReplyEmotion

        return [ReplyEmotion(self.handle_reply_emotion, self.handle_stream_start)]

    async def handle_user_prompt_submit(self, context: HookContext) -> HookResult:
        """Store the tone dictation heard this prompt in, to fire when the
        reply starts streaming. It replaces a tone left unfired by an earlier
        turn that ended before streaming."""
        provenance = get_input_provenance()
        tone = provenance.tone if provenance is not None else ""
        self._pending = [("user", tone)] if tone else []
        self._starts_turn = True
        return HookResult()

    async def handle_stream_start(self) -> None:
        """Fire the user's tone as the reply starts streaming, clearing the
        emotion the last turn left when this stream opens a new one."""
        pending, self._pending = self._pending, []
        if self._starts_turn:
            self._starts_turn = False
            current_reply_emotion.set("")
        await _fire_emotion_hooks(pending)

    async def handle_reply_emotion(self, emotion: str) -> None:
        """Fire the emotion the reply opens with."""
        await _fire_emotion_hooks([("assistant", emotion)])

    async def handle_structured_emotion(self, context: HookContext) -> HookResult:
        """Fire the tone a voice reply names in its `emotion` field.

        A turn that answers as `final_result` produces no text part, so the
        capability has no emoji to read: without this the tone would reach the
        voice and nothing else — not the avatar, not any other Emotion hook. A
        text turn carries an empty `emotion`, and its emoji already fired. A
        delegated run is not the user's reply, and its answer is text anyway.
        """
        event_data = context.event_data if isinstance(context.event_data, dict) else {}
        emotion = event_data.get("emotion")
        if event_data.get("nested_run") or not emotion:
            return HookResult()
        await self.handle_reply_emotion(str(emotion))
        return HookResult()


async def _fire_emotion_hooks(emotions: list[tuple[str, str]]) -> None:
    manager = get_run_hook_manager()
    for source, emotion in emotions:
        await manager.execute_hooks(
            HookEvent.EMOTION,
            {"emotion": emotion, "source": source},
            emotion=emotion,
            emotion_source=source,
        )
