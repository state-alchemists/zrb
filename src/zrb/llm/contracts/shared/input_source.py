"""Provenance for text entering an LLM chat turn."""

from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, TypeVar

from zrb.util.todo.duration import format_duration

if TYPE_CHECKING:
    from zrb.llm.contracts.types import ModelMessage
else:
    ModelMessage = object

_Message = TypeVar("_Message", bound="ModelMessage")


@dataclass(frozen=True, slots=True)
class InputProvenance:
    """Where a user turn came from, whether transcription may be unreliable,
    the tone it was said in when dictation heard one (*tone_score*: how
    sure, 0-1), and what the microphone heard around it: how long the
    utterance lasted, whether any of it was said over a reply
    (``is_over_speech``), and whether it was said over one long enough to
    pause it (``is_barge_in``). ``idle_seconds`` is the other half of the same
    question — how long the chat had been quiet before the turn arrived."""

    channel: str
    modality: str = "text"
    transcription: bool = False
    tone: str = ""
    tone_score: float = 0.0
    spoken_seconds: float = 0.0
    is_barge_in: bool = False
    is_over_speech: bool = False
    idle_seconds: float = 0.0

    def render(self) -> str:
        """Render the compact live-context description for this input."""
        label = self.channel
        if self.modality != "text":
            label = f"{label}/{self.modality}"
        if self.tone:
            label = f"{label}, sounding {self.tone} ({self.tone_score:.2f})"
        if self.spoken_seconds > 0:
            label = f"{label}, {_spoken(self.spoken_seconds)} spoken"
        if self.is_barge_in:
            label = f"{label}, talked over the reply"
        elif self.is_over_speech:
            label = f"{label}, partly over the reply"
        if self.idle_seconds >= 1:
            label = (
                f"{label}, after {format_duration(int(self.idle_seconds))} of silence"
            )
        return label


KEYBOARD_INPUT = InputProvenance("keyboard")
WEB_INPUT = InputProvenance("web")
# Not the user's words: a background command reporting that it ended.
BACKGROUND_INPUT = InputProvenance("background process")
# Not the user's words: another zrb chat session writing to this one (ADR-0091).
SESSION_INPUT = InputProvenance("another session")
DICTATION_INPUT = InputProvenance(
    "microphone", modality="dictation", transcription=True
)

_USER_CHANNELS = frozenset(
    source.channel for source in (KEYBOARD_INPUT, WEB_INPUT, DICTATION_INPUT)
)


def is_user_input(source: "InputProvenance | None") -> bool:
    """Whether *source* is the user's own words, not something arriving for them.

    Compared by channel, not by identity: a dictated turn carries the microphone's
    channel with that utterance's tone, length and barge-in filled in, so it is
    never the constant itself. A sub-agent's message carries no provenance at all,
    and a background command's notice and another session's message name
    themselves; anything unrecognised counts
    as not the user's, so a new source has to say where it comes from before it
    may speak for them.
    """
    return source is not None and source.channel in _USER_CHANNELS


def is_unattended_input(source: "InputProvenance | None") -> bool:
    """Whether *source* arrived with nobody typing it: a background command's
    notice or another session's message.

    Such a turn is not the user moving on: it is not recalled with Up Arrow,
    does not hush the voice, and counts toward its own limit on turns in a row
    without the user (`LLM_BACKGROUND_WAKE_MAX_CONSECUTIVE`,
    `LLM_SESSION_MESSAGE_MAX_CONSECUTIVE`)."""
    return source is not None and source.channel in _UNATTENDED_CHANNELS


_UNATTENDED_CHANNELS = frozenset(
    source.channel for source in (BACKGROUND_INPUT, SESSION_INPUT)
)

INPUT_CHANNEL_KEY = "zrb_input_channel"
"""The `ModelRequest.metadata` key naming the channel a steered message came in on.

A message handed to a running turn arrives as a plain user prompt, and its text
says nothing about who wrote it: a background command's wake-up reads like any
prompt, and a person may type `[SYSTEM ...]`. The channel is written here when
the message is steered (`steer_into_live_run`), and read by `is_user_request`.
pydantic-ai never sends metadata to the model. When the turn's history is
tidied, consecutive requests are merged into one (`ensure_alternating_roles`),
and the merged request keeps the channel through `keep_user_channel`.
"""


def is_user_request(message: object) -> bool:
    """Whether *message* is a request carrying words the user steered into a turn.

    Read from the channel recorded when it was steered, never from its text. A
    request with no channel recorded — a turn's opening prompt, a tool result, a
    system note — is not one.
    """
    metadata = getattr(message, "metadata", None)
    if not isinstance(metadata, Mapping):
        return False
    return metadata.get(INPUT_CHANNEL_KEY) in _USER_CHANNELS


def keep_user_channel(merged: _Message, absorbed: object) -> _Message:
    """*merged* still marked as the user's when the request it took in was.

    Merging keeps the first request's metadata, so a message the user typed
    after a tool result would lose its channel, and a Stop hook would no longer
    see that the user spoke in this turn.
    """
    if not is_user_request(absorbed) or is_user_request(merged):
        return merged
    channel = getattr(absorbed, "metadata", {})[INPUT_CHANNEL_KEY]
    return replace(
        merged, metadata={**(merged.metadata or {}), INPUT_CHANNEL_KEY: channel}
    )


def _spoken(seconds: float) -> str:
    """`6.4s`, `1m14s` — a dictated utterance is seconds long, so the tenth of
    a second stays useful until it runs past a minute."""
    if seconds < 60:
        return f"{seconds:.1f}s"
    return format_duration(int(seconds))
