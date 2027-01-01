"""Limits and compaction rules for a memory body: what fits, what grows, what a rewrite may do."""

from __future__ import annotations

import hashlib
import re

from zrb.config.config import CFG
from zrb.llm.contracts.memory.channel_guard import channel_reason
from zrb.llm.contracts.memory.vocabulary import KIND_DIARY, MAX_FACT_BODY_CHARS

# `HH:MM` on the 24-hour clock. A diary paragraph opens on the hour it happened
# at, so the earliest one a body carries is when its day began.
_HOUR = re.compile(r"\b(?:[01]\d|2[0-3]):[0-5]\d\b")


def body_error(body: str | None, kind: str) -> str | None:
    """Why *body*, as the caller wrote it, cannot be stored, or ``None``."""
    if body is None:
        return None
    limit = body_limit(kind)
    if len(body) > limit:
        return (
            f"The body is at most {limit} characters and this one is {len(body)}: "
            "a memory is a page, not a transcript."
        )
    # Only the channel: a body is evidence, written in whatever language its author uses.
    reason = channel_reason(body)
    if reason:
        return (
            f"The body cannot carry {reason}: it is prompt syntax, and a body is "
            "read back inside a later prompt. Wording is not judged here."
        )
    return None


def body_limit(kind: str) -> int:
    """The most characters a body of *kind* may hold."""
    if kind == KIND_DIARY:
        return CFG.LLM_MEMORY_DIARY_MAX_CHARS
    return MAX_FACT_BODY_CHARS


def compact_at(kind: str) -> int:
    """The length past which a body of *kind* is compacted, not grown.

    Only a diary has a threshold below its cap: a fact's body is replaced rather
    than carried forward. Clamped, because a threshold above the cap would ask for
    a page the cap refuses.
    """
    if kind != KIND_DIARY:
        return body_limit(kind)
    return min(CFG.LLM_MEMORY_DIARY_COMPACT_AT, CFG.LLM_MEMORY_DIARY_MAX_CHARS)


def body_overflow(merged: str, kind: str = KIND_DIARY) -> str | None:
    """Why the body a write would *become* cannot be stored, or ``None``.

    An append is measured as the whole it makes, and only the store's lock knows
    what that whole is: the caller's fragment already passed `body_error`.
    """
    limit = body_limit(kind)
    if len(merged) <= limit:
        return None
    return (
        f"The day's body would be {len(merged)} characters and the cap is "
        f"{limit}. Nothing was written. Shorten this paragraph, or replace the "
        "body as a whole; the cap is the setting `LLM_MEMORY_DIARY_MAX_CHARS`."
    )


def append_past_compaction(body: str, kind: str = KIND_DIARY) -> str | None:
    """Why a paragraph may not be added to the day this would make, or ``None``.

    Measured on the whole the append makes, like `body_overflow`. The page has to
    be compacted before it grows, because a day that only ever rewrites to its own
    ceiling leaves the next writer no room.
    """
    at = compact_at(kind)
    if len(body) <= at:
        return None
    return (
        f"The day's body would be {len(body)} characters, and a diary is "
        f"compacted from {at}: the paragraph is not too long, the page it joins "
        "is too full."
    )


def rewrite_not_compacted(
    before: str, after: str, kind: str = KIND_DIARY
) -> str | None:
    """Why a rewrite may not land at or over the compaction point, or ``None``.

    A rewrite skips `body_overflow`, so it is the one write that can carry a page
    to its ceiling: a day rewritten to just under the compaction point every turn
    compacts forever and frees nothing. From a page past the point a rewrite is a
    compaction and has to free something; from a page under it a rewrite may
    grow, but not past the point — growth is what an append is for.
    """
    at = compact_at(kind)
    if len(after) < at:
        return None
    if len(before) < at:
        return (
            f"The rewrite is {len(after)} characters and a diary is compacted "
            f"from {at}: a page under that grows by an append, one paragraph at a "
            "time, so a rewrite may not jump it to the ceiling in one write."
        )
    return (
        f"The day it replaces is {len(before)} characters and this rewrite is "
        f"{len(after)}: a diary is compacted from {at}, so a body that lands at "
        "or over that has freed nothing and the page is as full as it was."
    )


def rewrite_starts_later(before: str, after: str, kind: str = KIND_DIARY) -> str | None:
    """Why a rewrite may not open the day later than the day opened, or ``None``.

    A rewrite is the one write that can lose a paragraph, and the first one lost
    is the morning. A compaction keeps every moment and shortens the detail, so
    the hour the day began at survives it; a page that opens at 17:54 in place of
    one that opened at 06:37 is a new page wearing the day's name. A body naming
    no hour is passed, because it has no opening to keep.
    """
    if kind != KIND_DIARY:
        return None
    opened = first_hour(before)
    opens = first_hour(after)
    if opened is None or opens is None or opens <= opened:
        return None
    return (
        f"The day it replaces opened at {opened} and this rewrite opens at "
        f"{opens}: a compaction keeps the hour the day began at, so a day is "
        "compressed, not restarted."
    )


def first_hour(body: str) -> str | None:
    """The earliest ``HH:MM`` *body* names, or ``None`` when it names none."""
    hours = _HOUR.findall(body)
    return min(hours) if hours else None


def digest_body(body: str) -> str:
    """A short digest of a body: what a rewrite names as the page it read.

    Two reviewers on the same day can each read and compact it, and the second
    write would replace the first one's paragraph with a body that never held it.
    The digest is compared inside the lock, where the body it describes is the
    body being replaced.
    """
    return hashlib.sha256(body.encode("utf-8")).hexdigest()[:8]
