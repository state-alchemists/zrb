"""Prompt parts the system wrote, recognised by their text.

zrb's own notes open with `[SYSTEM ...]`, and a sensing plugin marks its nudge
`[<name>, not typed by the user]`. Who sent a request is recorded, not guessed
(`input_source.is_user_request`, `synthetic_part`); these checks only choose
between parts of one request, preferring a typed part over a note beside it.
They must never discard a person's only prompt: a person may type `[SYSTEM`.
"""

import re

_NUDGE_NOTE = r"\[[^\]\n]*not typed by the user[^\]\n]*\]"
_NUDGE_NOTE_RE = re.compile(rf"\s*{_NUDGE_NOTE}")
_SYSTEM_NOTE_RE = re.compile(rf"\s*(?:\[SYSTEM[\] ]|{_NUDGE_NOTE})")


def is_system_note(text: str) -> bool:
    """Whether *text* opens with a `[SYSTEM ...]` marker or a plugin's nudge marker."""
    return _SYSTEM_NOTE_RE.match(text) is not None


def is_nudge_note(text: str) -> bool:
    """Whether *text* opens with a plugin's `[..., not typed by the user]` marker."""
    return _NUDGE_NOTE_RE.match(text) is not None
