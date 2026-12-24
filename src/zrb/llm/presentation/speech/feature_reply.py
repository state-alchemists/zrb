"""How a speech session turns a finished reply into spoken clips.

A structured reply carries its own line for the ear; a prose reply is read
whole, after a repair when it marked none, unless the stream already spoke it.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable

from zrb.llm.capabilities.hook.contracts.interface import HookResult
from zrb.llm.contracts.shared.ambient_state import get_current_reply_emotion
from zrb.llm.contracts.util.spoken import split_spoken
from zrb.llm.presentation.speech.chunker import SpeechChunker
from zrb.llm.presentation.speech.config import SpeechConfig
from zrb.llm.presentation.speech.repair import SpeechRepairError
from zrb.llm.presentation.speech.reply_notice import ReplyNotice
from zrb.llm.presentation.speech.streamed_reply import StreamedReply
from zrb.llm.presentation.speech.text import clean_for_speech, without_blockquotes

# Logs under the feature's own name, so one logger setting covers the whole session.
logger = logging.getLogger("zrb.llm.presentation.speech.feature")


class ReplyVoice:
    """Speaks finished replies through *say*, a ``(text, voice=...)`` callable.

    *repair_line* gives the line the ear should have had for a reply that
    marked none, with its emotion.
    """

    def __init__(
        self,
        config: SpeechConfig,
        streamed_reply: StreamedReply,
        notice: ReplyNotice,
        say: Callable[..., None],
        get_voice: Callable[[str | None], str],
        is_enabled: Callable[[], bool],
        repair_line: Callable[[str], Awaitable[tuple[str, str]]],
    ) -> None:
        self._config = config
        self._streamed_reply = streamed_reply
        self._notice = notice
        self._say = say
        self._get_voice = get_voice
        self._is_enabled = is_enabled
        self._repair_line = repair_line
        # Bumped whenever what is pending stops mattering: an interrupt, or a
        # newer reply than a repair still being waited for.
        self._generation = 0

    @property
    def is_streaming(self) -> bool:
        """Whether the reply is spoken a sentence at a time as it is written."""
        return bool(self._config.stream)

    def invalidate(self) -> None:
        """Make a repair still being waited for stale."""
        self._generation += 1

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

    def speak_structured(
        self, event_data: dict, shown_reply: str | None = None
    ) -> HookResult | None:
        """Speak the voice turn's fields, or return None for a legacy reply."""
        spoken = event_data.get("spoken")
        if not isinstance(spoken, str):
            return None
        if not self._is_enabled():
            # `/speech` may be switched off while the reply is being written;
            # the payload was built before the toggle, so read the live state.
            return HookResult(success=True)
        if not spoken.strip():
            _log_unspoken_reply(event_data, shown_reply)
        if event_data.get("spoken_from_body") and self._has_stream_said_reply():
            # A prose answer the stream has already claimed: the user talked
            # over it, so it is not read now either.
            return HookResult(success=True)
        if self.is_streaming:
            self._streamed_reply.reset()
        self._say_structured(spoken, str(event_data.get("emotion") or ""))
        return HookResult(success=True)

    async def speak_unstructured(self, reply: str | None, event_data: dict) -> None:
        if reply and self._is_enabled():
            self._notice.note_reply(reply)
            self.note_body_cut_line(event_data)
        if self._has_stream_said_reply():
            return
        if not reply:
            return
        if self._notice.is_line_missing:
            await self._say_repaired(reply)
        else:
            self.say_reply(reply)

    def note_body_cut_line(self, event_data: dict) -> None:
        if self._is_enabled():
            self._notice.note_unsent_result(event_data)

    def _has_stream_said_reply(self) -> bool:
        """Whether the stream read this reply aloud, after flushing what it held."""
        if not self.is_streaming:
            return False
        self._streamed_reply.flush()
        has_claimed = self._streamed_reply.has_claimed_turn
        self._streamed_reply.reset()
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


def _log_unspoken_reply(event_data: dict, shown_reply: str | None) -> None:
    # Silence the model asked for and a line it forgot look the same from
    # here; writing it down is what lets the miss rate be counted.
    shown = (
        shown_reply if shown_reply is not None else str(event_data.get("output") or "")
    )
    logger.info(
        "The reply named no line for the ear: "
        f"{len(shown)} characters are shown and nothing is said."
    )
