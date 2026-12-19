"""Barge-in coordination between hands-free dictation and spoken replies."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import TYPE_CHECKING

from zrb.llm.presentation.dictation.config import DictationConfig
from zrb.llm.presentation.dictation.listen import Utterance
from zrb.llm.presentation.dictation.words import (
    BargeInIntent,
    count_words,
    is_said_alone,
    read_barge_in,
    split_phrases,
    strip_wake_word,
)

if TYPE_CHECKING:
    from zrb.llm.presentation.ui.any_ui import AnyUI

_INTERRUPTED = "✋ interrupted · go on…"
_PAUSED = "✋ paused · listening…"
# A cancelled turn is given this long to wind down before a redirect is sent.
_TURN_END_WAIT_SECONDS = 2.0


class DictationBargeIn:
    """Manage pausing, resuming, and stopping speech when the user speaks over zrb."""

    def __init__(
        self,
        config: DictationConfig,
        session_key: str,
        *,
        get_ui: Callable[[], "AnyUI | None"],
        get_resting_badge: Callable[[], str],
        set_resting_badge: Callable[[str], None],
        pause_speech: Callable[[str], None],
        resume_speech: Callable[[str], None],
        interrupt_speech: Callable[[str], None],
    ) -> None:
        self._config = config
        self._session_key = session_key
        self._get_ui = get_ui
        self._get_resting_badge = get_resting_badge
        self._set_resting_badge = set_resting_badge
        self._pause_speech = pause_speech
        self._resume_speech = resume_speech
        self._interrupt_speech = interrupt_speech
        self._wake_words = split_phrases(config.wake_words or [])
        self._stop_words = split_phrases(config.stop_words or [])
        self._hush_words = split_phrases(config.hush_words or [])
        self._polite_words = config.polite_words
        self._is_heard_over_zrb = False
        self._partial_barge_in_settled = False
        self._is_holding_speech = False
        self._badge_before_pause = get_resting_badge()

    def handle_barge_in(self) -> None:
        """Hold speech while the user talks over zrb when barge-in hold is enabled."""
        if self._partial_barge_in_settled:
            return
        is_first_report = not self._is_heard_over_zrb
        self._is_heard_over_zrb = True
        if not self._config.is_barge_in_hold_enabled:
            return
        if is_first_report:
            self._badge_before_pause = self._get_resting_badge()
        self._is_holding_speech = True
        self._pause_speech(self._session_key)
        self._set_resting_badge(_PAUSED)

    def settle(self, utterance: Utterance, is_meant_for_zrb: bool) -> None:
        """Stop zrb for words meant for it, or resume a loudness hold otherwise."""
        if not utterance.is_over_speech:
            self._partial_barge_in_settled = False
            return
        if self._partial_barge_in_settled:
            self._partial_barge_in_settled = False
            return
        if not is_meant_for_zrb:
            self.release()
        elif self._is_heard_over_zrb or not utterance.is_barge_in:
            self._stop_speech()
        self._partial_barge_in_settled = False

    def release(self) -> None:
        """Restore held speech and clear pending barge-in state."""
        self._is_heard_over_zrb = False
        self._partial_barge_in_settled = False
        if not self._is_holding_speech:
            return
        self._is_holding_speech = False
        self._resume_speech(self._session_key)
        self._set_resting_badge(self._badge_before_pause)

    def set_partial_over_zrb(self, is_over_speech: bool) -> None:
        """Remember whether the live partial belongs to speech over zrb."""
        if not self._partial_barge_in_settled:
            self._is_heard_over_zrb = is_over_speech

    def handle_partial(self, partial: str) -> None:
        """Stop speech early when a live partial confirms a wake word or bare stop."""
        if not self._is_heard_over_zrb:
            return
        if self._wake_words:
            if strip_wake_word(partial, self._wake_words) is not None:
                self._stop_speech()
            return
        if not self._config.is_barge_in_hold_enabled:
            if is_said_alone(partial, self._stop_words, self._polite_words):
                self._stop_speech()

    def is_interrupting(self, utterance: Utterance) -> bool:
        """Whether *utterance* talks over zrb's voice or an active turn."""
        if utterance.is_over_speech:
            return True
        if not self._config.is_barge_in_enabled:
            return False
        ui = self._get_ui()
        return ui is not None and ui.session.is_thinking

    async def should_send(self, utterance: Utterance, command: str) -> bool:
        """Act on a barge-in utterance and return whether it proceeds as a message."""
        ui = self._get_ui()
        if ui is None or ui.input.is_waiting_for_answer:
            return True
        intent = await self._get_intent(command)
        if intent == "stop":
            self.settle(utterance, True)
            ui.session.cancel_current_turn("barge_in")
            self._set_resting_badge("✋ stopped · listening")
            return False
        if intent == "hush":
            self.settle(utterance, True)
            self._set_resting_badge("✋ hushed · listening")
            return False
        if intent == "redirect":
            self.settle(utterance, True)
            ui.session.cancel_current_turn("barge_in")
            await _wait_for_turn_to_end(ui)
        return True

    def _stop_speech(self) -> None:
        self._is_heard_over_zrb = False
        self._partial_barge_in_settled = True
        self._is_holding_speech = False
        self._interrupt_speech(self._session_key)
        self._set_resting_badge(_INTERRUPTED)

    async def _get_intent(self, command: str) -> BargeInIntent:
        read = read_barge_in(
            command, self._stop_words, self._hush_words, self._polite_words
        )
        if read is not None:
            return read
        if not self._config.interrupt_judge_enabled:
            return "ask"
        if count_words(command) > (self._config.interrupt_judge_max_words or 0):
            return "ask"
        # lazy: heavy transitive (pydantic_ai) via zrb.llm.presentation.dictation.interrupt_judge
        from zrb.llm.presentation.dictation.interrupt_judge import judge_barge_in

        verdict = await judge_barge_in(
            command,
            self._config.interrupt_judge_model or None,
            self._config.interrupt_judge_timeout,
        )
        return verdict.intent if verdict is not None else "ask"


async def _wait_for_turn_to_end(ui: "AnyUI") -> None:
    """Wait briefly for a cancelled turn to wind down before sending a redirect."""
    deadline = asyncio.get_running_loop().time() + _TURN_END_WAIT_SECONDS
    while ui.session.is_turn_running and asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(0.05)
