"""Write-time checks for a memory entry's single fields: claim, id, reason, evidence, handover."""

from __future__ import annotations

import re

from zrb.config.config import CFG
from zrb.llm.contracts.memory.channel_guard import channel_reason
from zrb.llm.contracts.memory.vocabulary import (
    DIARY_REASONS,
    KIND_DIARY,
    LINE_BREAKS,
    MAX_CLAIM_CHARS,
    MAX_EVIDENCE_CHARS,
    MAX_ID_CHARS,
    REASONS,
)

_ID = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
# A full stop, `!` or `?` followed by a space: where `cut_claim` may end a claim.
_SENTENCE_END = re.compile(r"[.!?](?=\s)")


def claim_error(claim: str) -> str | None:
    """Why *claim* cannot be stored, or ``None`` when it can."""
    text = claim.strip()
    if not text:
        return (
            "A claim is required: one sentence saying what is true. "
            "[SYSTEM SUGGESTION]: re-send with the sentence itself, not a title."
        )
    if any(line_break in claim for line_break in LINE_BREAKS):
        return (
            "A claim is one line; this one wraps. Put the detail in `body` — it "
            "is evidence and is never injected. [SYSTEM SUGGESTION]: re-send with "
            "the sentence alone."
        )
    if len(text) > MAX_CLAIM_CHARS:
        return (
            f"A claim is at most {MAX_CLAIM_CHARS} characters and this one is "
            f"{len(text)}. Shorten it to the part a later session must see; the "
            "rest belongs in `body`."
        )
    reason = channel_reason(text)
    if reason:
        return (
            f"A claim cannot carry {reason}: it is prompt syntax, and a claim "
            "states what is true. Every pinned claim is read back inside a future "
            "prompt. Put the wording in `body`, which is evidence and is never "
            "injected."
        )
    return None


def cut_claim(claim: str) -> str:
    """*claim* cut to fit `MAX_CLAIM_CHARS`, or as it is when it already fits.

    Only a one-line claim is cut: a wrapped one is `claim_error`'s to refuse. The
    cut falls at the last sentence end in the second half of the limit, else at a
    word, with an ellipsis so a reader can tell it was shortened.
    """
    text = claim.strip()
    if len(text) <= MAX_CLAIM_CHARS or any(mark in text for mark in LINE_BREAKS):
        return text
    sentence_end = _last_sentence_end_within_limit(text)
    if sentence_end is not None:
        return text[:sentence_end]
    return _cut_at_word(text) + "…"


def id_error(fact_id: str) -> str | None:
    """Why *fact_id* cannot name a fact, or ``None`` when it can."""
    text = fact_id.strip()
    if not text:
        return (
            "`id` is required and is the subject: e.g. `staging-ssh-port`. "
            "[SYSTEM SUGGESTION]: search first, then re-use the existing id when "
            "the subject is already known."
        )
    if len(text) > MAX_ID_CHARS:
        return f"`id` is at most {MAX_ID_CHARS} characters and this one is {len(text)}."
    if not _ID.match(text):
        return (
            f"`id` must be kebab-case ({text!r} is not): lowercase letters, "
            "digits and single hyphens, no path separator and no dot."
        )
    return None


def reason_error(reason: str, kind: str) -> str | None:
    """Why *reason* cannot retire an entry of *kind*, or ``None`` when it can."""
    if reason not in REASONS:
        return f"`reason` is one of {', '.join(REASONS)}; {reason!r} is not."
    allowed = DIARY_REASONS if kind == KIND_DIARY else REASONS
    if reason not in allowed:
        return (
            f"A diary entry is forgotten only as `wrong`: a day does not go "
            f"stale and is never done ({reason!r} was given)."
        )
    return None


def evidence_error(evidence: str | None) -> str | None:
    """Why *evidence* cannot ride with a learning, or ``None`` when it can.

    A learning is an induction, so the encounters that earned it are part of the
    claim: "seen a few times" is a claim nobody can check, and three session ids
    are one a later session can open. It is one line and bounded because it is
    written into the same frontmatter a diff reads.
    """
    if evidence is None:
        return None
    text = evidence.strip()
    if not text:
        return None
    if any(line_break in text for line_break in LINE_BREAKS):
        return (
            "`evidence` is one line: name the sessions or the occurrences the "
            "learning was earned in, and tell the story in `body`."
        )
    if len(text) > MAX_EVIDENCE_CHARS:
        return (
            f"`evidence` is at most {MAX_EVIDENCE_CHARS} characters; {len(text)} "
            "were given. Name the encounters, not the account of them."
        )
    return None


def handover_error(handover: str | None) -> str | None:
    """Why *handover* cannot be stored, or ``None`` when it can."""
    if handover is None:
        return None
    if any(line_break in handover for line_break in LINE_BREAKS):
        return (
            "A handover is one line of state of play, not paragraphs: the file "
            "stores it as one frontmatter field, so a line break keeps only the "
            "first line, and a `---` line ends the frontmatter entirely — a "
            "forgotten day then reads back as active. Put the detail in `body` — "
            "it is evidence and is never injected. [SYSTEM SUGGESTION]: re-send "
            "with the state of play alone."
        )
    limit = CFG.LLM_MEMORY_HANDOVER_MAX_CHARS
    if len(handover) > limit:
        return (
            f"A handover is at most {limit} characters and this one "
            f"is {len(handover)}: it is the state of play, not the day."
        )
    return channel_reason(handover)


def _last_sentence_end_within_limit(text: str) -> int | None:
    ends = [
        match.end()
        for match in _SENTENCE_END.finditer(text[: MAX_CLAIM_CHARS + 1])
        if MAX_CLAIM_CHARS // 2 <= match.end() <= MAX_CLAIM_CHARS
    ]
    return ends[-1] if ends else None


def _cut_at_word(text: str) -> str:
    head = text[: MAX_CLAIM_CHARS - 1]
    if not text[MAX_CLAIM_CHARS - 1].isspace() and " " in head:
        head = head.rsplit(" ", 1)[0]
    return head.rstrip(" ,;:-")
