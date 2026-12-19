"""Hands-free utterance filtering, wake-word handling, and reply assembly."""

from __future__ import annotations

import dataclasses
from typing import TYPE_CHECKING

from zrb.llm.contracts.shared.input_source import DICTATION_INPUT
from zrb.llm.presentation.dictation.config import DictationConfig
from zrb.llm.presentation.dictation.emotion import Tone
from zrb.llm.presentation.dictation.listen import Utterance
from zrb.llm.presentation.dictation.words import (
    count_words,
    is_answer,
    is_said_alone,
    is_transcriber_guess,
    split_phrases,
    strip_wake_word,
    to_answer,
)
from zrb.llm.presentation.ui.trigger import TriggerReply

if TYPE_CHECKING:
    from zrb.llm.contracts.ui.any_ui_input import AnyUIInput
    from zrb.llm.presentation.ui.any_ui import AnyUI

_MAX_QUOTED_CHARS = 40


class DictationCommandFilter:
    """Filter hands-free transcripts and turn accepted commands into replies."""

    def __init__(self, config: DictationConfig) -> None:
        self._config = config
        self._wake_words = split_phrases(config.wake_words or [])
        self._approve_words = split_phrases(config.approve_words or [])
        self._deny_words = split_phrases(config.deny_words or [])
        self._stop_words = split_phrases(config.stop_words or [])
        self._polite_words = config.polite_words
        self._armed_until = 0.0

    @property
    def wake_words(self) -> list[list[str]]:
        return self._wake_words

    @property
    def stop_words(self) -> list[list[str]]:
        return self._stop_words

    def arm_wake_window(self, ended_at: float) -> None:
        self._armed_until = ended_at + (self._config.wake_window or 0)

    def reset_wake_window(self) -> None:
        self._armed_until = 0.0

    def get_noise_rejection_reason(self, text: str) -> str:
        """Why hands-free *text* is not the user's words, or ``""``."""
        if not text or self.is_answer_or_stop(text):
            return ""
        if is_transcriber_guess(text) and not self.is_wake_worded(text):
            return "the transcriber guessing at noise"
        return ""

    def is_wake_worded(self, text: str) -> bool:
        """Whether *text* starts with a wake word; false with none set."""
        return (
            bool(self._wake_words)
            and strip_wake_word(text, self._wake_words) is not None
        )

    def is_answer_or_stop(self, text: str) -> bool:
        """Whether *text* is only a stop, or only a yes or a no."""
        if is_said_alone(text, self._stop_words, self._polite_words):
            return True
        return is_answer(
            text, self._approve_words, self._deny_words, self._polite_words
        )

    def get_short_command_reason(
        self, command: str, is_interrupting: bool, ui: "AnyUI | None"
    ) -> str:
        """Why *command* has too few words to reach the model, or ``""``."""
        if self.is_answer_or_stop(command):
            return ""
        if is_interrupting:
            minimum, why = self._config.barge_in_min_words, "too few words to interrupt"
        else:
            minimum, why = self._config.min_words, "too few words"
        if count_words(command) >= (minimum or 0):
            return ""
        if ui is not None and ui.input.is_waiting_for_answer:
            return ""
        return why

    def extract_command(self, utterance: Utterance, text: str) -> str | None:
        """*text* past its wake word; ``""`` for the wake word alone, and
        ``None`` for no words or none meant for zrb."""
        if not text:
            return None
        command = strip_wake_word(text, self._wake_words)
        # Compare speech time, not transcription completion; transcription can take
        # seconds.
        if command is None and utterance.started_at < self._armed_until:
            command = text
        return command

    def build_trigger_reply(
        self, command: str, utterance: Utterance, tone: Tone | None = None
    ) -> TriggerReply:
        reply = TriggerReply(
            command,
            approval=to_answer(
                command, self._approve_words, self._deny_words, self._polite_words
            ),
            started_at=utterance.started_at,
            send_now=True,
        )
        source = dataclasses.replace(
            DICTATION_INPUT,
            tone=tone.emotion if tone is not None else "",
            tone_score=tone.score if tone is not None else 0.0,
            spoken_seconds=max(0.0, utterance.ended_at - utterance.started_at),
            is_barge_in=utterance.is_barge_in,
            is_over_speech=utterance.is_over_speech,
        )
        object.__setattr__(reply, "source", source)
        return reply


def is_pending_since(input_role: "AnyUIInput", started_at: float) -> bool:
    """Whether the prompt on screen was already waiting when the user spoke."""
    since = input_role.pending_answer_since
    return since is not None and since <= started_at


def quote_for_badge(text: str) -> str:
    """*text* on one line, cut to fit a status bar."""
    line = " ".join(text.split())
    if len(line) > _MAX_QUOTED_CHARS:
        line = line[: _MAX_QUOTED_CHARS - 1].rstrip() + "…"
    return f'"{line}"'
