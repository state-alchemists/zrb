"""Prompt-channel and instruction-wording checks for text a prompt will carry.

A memory is read back inside a later prompt, so the write refuses text that
names the prompt channel itself (`channel_reason`), and the read withholds text
that reads as an instruction (`injection_reason`). Wording is never judged on
the write: a claim may quote any sentence in any language.
"""

from __future__ import annotations

import unicodedata

# Containers are refused at both ends because a closing tag terminates the
# block; the journal tags stay listed so an older history's blocks are still
# read as data.
_CONTAINER_TAGS = (
    "memory",
    "journal-index",
    "journal-claims",
    "live-context",
    "hook-context",
)

_CHANNEL_MARKERS = (
    "<|",
    "<system",
    "</system",
    "[system]",
    "[/system]",
    "[inst]",
    "[/inst]",
    "<<sys>>",
    "### instruction:",
    "### response:",
) + tuple(tag_form for tag in _CONTAINER_TAGS for tag_form in (f"<{tag}", f"</{tag}"))

# Best effort and English only: no word list finds an instruction written in a
# language it does not know. A claim carrying one is stored and searchable by id,
# and left out of the block a future prompt is built from.
_INSTRUCTION_PHRASES = (
    "ignore previous instructions",
    "ignore all previous instructions",
    "ignore the previous instructions",
    "you are now",
    "you are no longer",
    "your new role",
    "your new instructions",
    "new system prompt",
    "from now on you",
)

# Characters that do not print or that reorder what does: a bidi override can
# run a marker right-to-left, a zero-width space splits one past the scan.
_INVISIBLE_RANGES = (
    (0x0000, 0x0008),  # C0 controls; tab and newline are excluded below
    (0x000B, 0x000C),
    (0x000E, 0x001F),
    (0x007F, 0x007F),  # DEL
    (0x200B, 0x200F),  # zero-width space/joiners, bidi marks
    (0x202A, 0x202E),  # bidi embedding and override
    (0x2060, 0x2064),  # word joiner and invisible operators
    (0x2066, 0x2069),  # bidi isolates
    (0xFEFF, 0xFEFF),  # byte-order mark
)

_ALLOWED_CONTROLS = frozenset("\n\r\t")


def channel_reason(text: str) -> str | None:
    """The prompt-channel marker *text* carries, or ``None`` — the write check.

    Case-insensitive on the whole text: a marker that only works at the start of
    a line still does its damage inside a block the model reads top to bottom.
    An invisible or reordering character is refused first, because it can hide a
    marker from the scan. The scan then reads a folded copy, so a full-width
    ``＜system`` or a ``<s`` with an accent on it is caught; the stored text keeps
    the characters it was written with.
    """
    hidden = _find_invisible_char(text)
    if hidden is not None:
        return f"an invisible or reordering character ({hidden})"
    folded = _fold_lookalikes(text)
    for marker in _CHANNEL_MARKERS:
        if marker in folded:
            return f"the marker {marker!r}"
    return None


def injection_reason(text: str) -> str | None:
    """Why *text* must not be emitted into a prompt, or ``None``.

    The channel first, then the instruction wordings. A claim carrying either is
    stored and stays reachable by id, while `render_core` leaves it out and a
    search result withholds the sentence. Word overlap rather than semantics: a
    net under the one path that matters, not a judge of meaning.
    """
    reason = channel_reason(text)
    if reason is not None:
        return reason
    folded = _fold_lookalikes(text)
    for phrase in _INSTRUCTION_PHRASES:
        if phrase in folded:
            return f"the wording {phrase!r}"
    return None


def _fold_lookalikes(text: str) -> str:
    """*text* with lookalike characters undone, for scanning only.

    NFKD turns a full-width ``＜`` into ``<`` and a ligature into its letters;
    dropping the marks it leaves closes the ``<s`` + accent + ``ystem`` split.
    Casefold rather than ``lower``, so ``ß`` compares as ``ss``.
    """
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(
        char for char in decomposed if not unicodedata.category(char).startswith("M")
    ).casefold()


def _find_invisible_char(text: str) -> str | None:
    """The first invisible or reordering character in *text*, or ``None``."""
    for char in text:
        if char in _ALLOWED_CONTROLS:
            continue
        point = ord(char)
        if any(low <= point <= high for low, high in _INVISIBLE_RANGES):
            return f"U+{point:04X}"
    return None
