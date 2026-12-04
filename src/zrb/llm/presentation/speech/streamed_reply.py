"""Speaking a reply a sentence at a time, while the model writes it.

Every sentence the reply means for the ear is said as it completes — a
`<spoken>` block's own words, and, in a reply that opens none, its prose. Text
written before a tool call is spoken when the call starts, so "Let me run the
tests." is heard before the tests run. Once a block opens, only what the block
holds is said: the prose around it is for the eye.

A reply that streams nothing is read when the turn ends, by the stop hook, and
a reply that answered as a tool call — the three-field shape — has its line in
the call's arguments, which never streams as text at all.

Events are read by their ``event_kind``/``part_kind`` tags rather than their
classes, so speech never imports pydantic-ai.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any

from zrb.llm.contracts.util.spoken import SpokenSplitter
from zrb.llm.presentation.speech.chunker import SpeechChunker


class StreamedReply:
    """The part of one turn's last response already spoken, and what is left.

    Every sentence the response means for the ear is said as it completes, and
    the response claims the turn once one has been said: the stop hook must not
    read it again. A claim made by an earlier response in the same turn is not
    carried into this one (`_reset_spoken`), so words spoken before a tool call
    do not silence the answer written after it. A session that summarizes long
    replies does not stream them (`SpeechSession`).

    *max_chars*, when given, is the longest run of prose said as one piece:
    the speech backend's own limit, which the chunker cannot know. Events
    arrive on the event loop and the turn ends on a hook thread, so every
    method holds a lock.
    """

    def __init__(
        self, say: Callable[[str], None], max_chars: int | None = None
    ) -> None:
        self._say = say
        self._lock = threading.Lock()
        self._chunker = (
            SpeechChunker() if max_chars is None else SpeechChunker(max_chars=max_chars)
        )
        self._spoken = SpokenSplitter()
        # Prose outside a block is said too: it is what the model writes while it
        # works, and a line before a tool call is meant to be heard before the
        # call runs. Once a block opens, only the block is said.
        self._has_spoken = False
        self._is_muted = False
        self._was_muted = False

    @property
    def has_claimed_turn(self) -> bool:
        """Whether the last response is streaming's to speak: some of it was
        spoken, or the user talked over it. Either way, that message must not be
        spoken again when the turn ends — while a response that said nothing
        is still the turn's last word and the stop hook's to read."""
        return self._has_spoken or self._was_muted

    def handle_event(self, event: Any) -> None:
        """Speak whatever sentences *event* completes."""
        with self._lock:
            if self._is_muted and not _is_response_start(event):
                return
            self._is_muted = False
            if _is_response_start(event):
                # A new response is a new message: a block the last one left
                # open ran to its end, not into this one.
                self._reset_spoken()
                # And nobody has talked over it: a hush that arrived before it
                # started — a new message submitted between turns, which is what
                # `interrupt_speech` does — muted a response that was already
                # over, and must not go on claiming this one. `_was_muted` is
                # for the response the user actually talked over, and that one
                # has already started (its `part_start` came before the hush).
                self._was_muted = False
            self._speak(self._read(event))

    def mute_response(self) -> None:
        """Say nothing more of the response being written, for a user who
        talked over it; the model's next response is spoken again. What the
        user said reaches the run as a steer, so the run keeps going.

        The claim this makes is on the response being written: one that starts
        after it is spoken as usual (`handle_event`)."""
        with self._lock:
            self._chunker.reset()
            self._reset_spoken()
            self._is_muted = self._was_muted = True

    def flush(self) -> None:
        """Speak what is left of the turn, however short; it has ended."""
        with self._lock:
            if not self._is_muted:
                self._speak(self._flush())

    def reset(self) -> None:
        """Drop the turn without speaking the rest of it."""
        with self._lock:
            self._reset()

    def _reset(self) -> None:
        self._chunker.reset()
        self._reset_spoken()
        self._is_muted = self._was_muted = False

    def _reset_spoken(self) -> None:
        """A fresh message: a new splitter, and no claim yet.

        The claim is the *response's*, not the turn's. A block said in an earlier
        response has already been heard and says nothing about this one, so
        leaving `_has_spoken` set would mark the turn spoken from its first block
        and lose the words the last response still owes the ear."""
        self._spoken.reset()
        self._has_spoken = False

    def _read(self, event: Any) -> list[str]:
        kind = getattr(event, "event_kind", None)
        if kind == "part_start":
            part_kind = getattr(event.part, "part_kind", None)
            if part_kind == "text":
                return self._chunker.feed(
                    self._sayable(getattr(event.part, "content", "") or "")
                )
            if part_kind in ("tool-call", "builtin-tool-call"):
                return self._flush()
            return []
        if kind == "part_delta":
            delta = event.delta
            if getattr(delta, "part_delta_kind", None) == "text":
                return self._chunker.feed(
                    self._sayable(getattr(delta, "content_delta", "") or "")
                )
            return []
        if kind == "part_end" and getattr(event.part, "part_kind", None) == "text":
            return self._flush()
        if kind in ("function_tool_call", "agent_run_result"):
            return self._flush()
        return []

    def _sayable(self, text: str) -> str:
        """What of *text* is meant for the ear: the prose of a reply that opened
        no block, or a block's own words once one has."""
        return self._spoken.feed(text)[1]

    def _flush(self) -> list[str]:
        """Every sentence still held: the text, or the reply, ends here."""
        said_so_far = self._spoken.flush()[1]
        chunks = self._chunker.feed(said_so_far) if said_so_far else []
        return chunks + self._chunker.flush()

    def _speak(self, chunks: list[str]) -> None:
        for chunk in chunks:
            self._say(chunk)
            self._has_spoken = True


def _is_response_start(event: Any) -> bool:
    """Whether *event* opens a new model response: its first part."""
    return (
        getattr(event, "event_kind", None) == "part_start"
        and getattr(event, "index", None) == 0
    )
