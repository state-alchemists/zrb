"""The write verb: decide what a call means, refuse what cannot apply, dispatch.

`remember` is the only way a memory changes. A fact, a loop, a diary entry and a
handover are one call with different fields, so the validation happens here once
and the fact and diary paths below it each own their merge.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import Field

from zrb.config.config import CFG
from zrb.llm.capabilities.tool.memory.diary import write_diary
from zrb.llm.capabilities.tool.memory.fact import write_fact
from zrb.llm.capabilities.tool.purpose import Purpose, requires_purpose
from zrb.llm.contracts.memory.model import (
    BODY_APPEND,
    BODY_MODES,
    BODY_REPLACE,
    KIND_DIARY,
    KIND_FACT,
    KIND_LEARNING,
    KINDS,
    body_limit,
    compact_at,
    cut_claim,
    date_error,
)
from zrb.llm.contracts.memory.vocabulary import MAX_CLAIM_CHARS

_NOT_A_KIND = (
    f"`kind` is one of {', '.join(KINDS)}. A fact is a belief, a loop is a fact "
    "you owe, a learning is a way of working earned by meeting the same pattern "
    "again, a diary entry is a day."
)


@requires_purpose
def remember(
    id: Annotated[
        str,
        Field(
            description=(
                "The subject, kebab-case: `staging-ssh-port`, not a title or a "
                "path. Re-using an id revises that claim — that is the whole "
                "deduplication rule."
            )
        ),
    ],
    claim: Annotated[
        str | None,
        Field(
            description=(
                "One sentence, at most 160 characters, saying what is true; a "
                "longer one is stored cut and the result says what was kept. This "
                "is what a future session reads, without the body, so give it no "
                "wider scope than its evidence. The evidence goes in `body`. "
                "Omit it only when revising a diary that already has one — a "
                "handover that moved does not rewrite the day's claim."
            )
        ),
    ] = None,
    kind: Annotated[
        str | None,
        Field(
            description=(
                "fact (default) for a belief; loop for a fact you owe and have "
                "not closed; learning for a way of working earned by meeting the "
                "same pattern again; diary for a day. A diary entry's id is its "
                "date. "
                "Omit it when revising: the existing kind is kept, so revising a "
                "loop with the normal form does not turn it into a fact."
            )
        ),
    ] = None,
    pin: Annotated[
        bool | None,
        Field(
            description=(
                "True keeps the claim in the core, read on every first turn. "
                "Omit to keep what the fact already says; False unpins."
            )
        ),
    ] = None,
    tags: Annotated[
        list[str] | None,
        Field(description="Free words search matches at medium weight."),
    ] = None,
    cues: Annotated[
        list[str] | None,
        Field(
            description=(
                "The exact names this claim is about — directories, services, "
                "ids — kept beside it so a shortened sentence does not lose them. "
                "A claim that counts its members ('six directories') must list "
                "every one here, or the write is refused: a count whose names are "
                "missing cannot be acted on by a later session."
            )
        ),
    ] = None,
    closed_set: Annotated[
        bool | None,
        Field(
            description=(
                "True says `cues` is exhaustive: a name outside the list is "
                "excluded, not merely unlisted. The block then shows the list "
                "after the claim, so the reader knows the set is closed."
            )
        ),
    ] = None,
    applies_when: Annotated[
        str | None,
        Field(
            description=(
                "Prose saying when the claim stops being true, e.g. 'until "
                "hosts/staging.yml changes'. A claim about a state names the "
                "event that ends it. Read by a later session, never evaluated by "
                "code."
            )
        ),
    ] = None,
    when: Annotated[
        list[str] | None,
        Field(
            description=(
                "Optional day-granularity schedule for an unpinned fact or "
                "learning shown in `## Active Today (<date>)`: day names "
                "(`mon`..`sun`), `weekday`, `weekend`, `month-start`, "
                "`month-end`, `YYYY-MM-DD`, `YYYY-MM-DD..YYYY-MM-DD`, or date "
                "globs like `*-12-*`. Pass `[]` to clear. Cannot be combined "
                "with `pin=True` or `kind='loop'`."
            )
        ),
    ] = None,
    until: Annotated[
        str | None,
        Field(
            description=(
                "Optional ISO expiry date `YYYY-MM-DD` after which this fact "
                "stops auto-injecting and disappears from active search and "
                "cues. Pass `''` to clear."
            )
        ),
    ] = None,
    evidence: Annotated[
        str | None,
        Field(
            description=(
                "A learning only: the encounters that earned it — session ids, or "
                "the occasions the pattern was met — on one line, at most 400 "
                "characters. 'Seen a few times' is a claim nobody can check; three "
                "ids are one a later session can open. The account of what those "
                "encounters were belongs in `body`."
            )
        ),
    ] = None,
    source: Annotated[
        str | None,
        Field(
            description=(
                "Where it came from: `user` for something they said, "
                "`observed`, or `session <date>`. This is what separates 'you "
                "told me' from 'I inferred it'."
            )
        ),
    ] = None,
    handover: Annotated[
        str | None,
        Field(
            description=(
                "Diary only: the state of play for the next session, at most the "
                "handover cap this tool's description states. It replaces the "
                "day's previous handover."
            )
        ),
    ] = None,
    body: Annotated[
        str | None,
        Field(
            description=(
                "Evidence: quotes, links, what was tried. Never injected, so it "
                "may be as long as a page; the lengths this run enforces are in "
                "this tool's description."
            )
        ),
    ] = None,
    body_mode: Annotated[
        str | None,
        Field(
            description=(
                "Diary only: 'w' replaces the body (the default); 'a' appends this "
                "paragraph to the one already stored, so adding to a day does not "
                "mean reading it back and sending it again. An append is measured "
                "against the diary body cap as the whole it becomes, and a replace "
                "of a day that exists needs `body_digest`: a whole page can always "
                "be shortened, so only the digest tells a compaction from an "
                "erasure."
            )
        ),
    ] = None,
    body_digest: Annotated[
        str | None,
        Field(
            description=(
                "Diary only, with body_mode='w', and required to replace a day that "
                "already exists: the digest shown beside the body you read. A "
                "rewrite naming no page is refused, because a first write of a day "
                "has read nothing and would otherwise replace the day's morning with "
                "its own evening. A digest that no longer matches the stored day is "
                "refused instead of overwriting a paragraph written after you read "
                "it; either refusal carries the day as it is now, with the digest "
                "that answers it."
            )
        ),
    ] = None,
    scope: Annotated[
        str | None,
        Field(
            description=(
                "Hierarchical scope for a fact or diary handover, e.g. '*', "
                "'work/acme', or 'work/acme/payments'. Omit to preserve an "
                "existing fact's scope (or default to '*' on a new entry). On "
                "a diary entry, `scope` keys only `handovers[scope]`; the "
                "day's narrative itself is your global daily timeline."
            )
        ),
    ] = None,
    purpose: Purpose = "",
) -> str:
    """Records a claim, an open loop, a diary entry, or a day's handover.

    Use it when a later session would otherwise rediscover what this one learned:
    a decision still in force, a root cause, a preference the user stated, a fact
    about a host or a repository, or a thread left open. A moment between you and
    the user belongs in the diary's body, quoted, with one line of why it
    mattered — a note may not, because a note is a claim about the world.

    Scope a claim to its evidence: one case is not a rule.

    The core is capped and enforced by refusal: if pinning would exceed it,
    nothing is written and the refusal names the deficit. Forget something first
    rather than shortening the claim to fit.
    """
    id = id.strip()
    claim, cut_note = _fit_claim(claim)
    result = _remember(
        id,
        claim,
        kind,
        pin,
        tags,
        cues,
        closed_set,
        applies_when,
        evidence,
        source,
        handover,
        body,
        body_mode,
        body_digest,
        scope,
        when=when,
        until=until,
    )
    return f"{result} {cut_note}" if cut_note and _is_write_report(result) else result


def _remember(
    id: str,
    claim: str | None,
    kind: str | None,
    pin: bool | None,
    tags: list[str] | None,
    cues: list[str] | None,
    closed_set: bool | None,
    applies_when: str | None,
    evidence: str | None,
    source: str | None,
    handover: str | None,
    body: str | None,
    body_mode: str | None,
    body_digest: str | None,
    scope: str | None = None,
    *,
    when: list[str] | None = None,
    until: str | None = None,
) -> str:
    """The write `remember` decided on, for a claim that already fits."""
    wanted_kind = _resolve_kind(kind, id)
    if wanted_kind is not None and wanted_kind not in KINDS:
        return f"{_NOT_A_KIND} [SYSTEM SUGGESTION]: retry with one of them."
    problem = _not_a_diary_error(wanted_kind, body_mode, body_digest)
    if problem:
        return problem
    if (
        evidence is not None
        and wanted_kind is not None
        and wanted_kind != KIND_LEARNING
    ):
        return (
            "`evidence` belongs to a learning: it names the encounters that "
            "earned a way of working, and a fact was told or seen once. [SYSTEM "
            "SUGGESTION]: nothing was written — drop `evidence`, or write this as "
            "kind='learning'."
        )
    if wanted_kind == KIND_DIARY:
        problem = _diary_argument_error(
            pin, body_mode, body, body_digest, cues, closed_set, when, until
        )
        if problem:
            return problem
        return write_diary(
            id,
            claim,
            handover,
            source,
            body,
            _should_append(body_mode),
            body_digest,
            scope,
        )
    if claim is None:
        return (
            "A fact needs a `claim`: one sentence saying what is true. Omit it "
            "only when revising a diary that already has one. [SYSTEM "
            "SUGGESTION]: re-send with the sentence."
        )
    return write_fact(
        id,
        claim,
        wanted_kind,
        pin,
        tags,
        cues,
        closed_set,
        applies_when,
        source,
        evidence,
        body,
        scope,
        when=when,
        until=until,
    )


def _remember_description() -> str:
    """`remember`'s description with the lengths this run actually enforces.

    Read at call time rather than import because `zrb_init.py` loads after the
    modules do (R3, ADR-0071).
    """
    return (
        f"{remember.__doc__ or ''}\n\n"
        f"A page holds {body_limit(KIND_FACT)} characters for a fact and "
        f"{body_limit(KIND_DIARY)} for a day, and the day is compacted from "
        f"{compact_at(KIND_DIARY)}; a handover holds "
        f"{CFG.LLM_MEMORY_HANDOVER_MAX_CHARS}."
    )


setattr(remember, "__description__", _remember_description)


def _fit_claim(claim: str | None) -> tuple[str | None, str]:
    """*claim* cut to the limit, and the sentence telling the caller what was kept.

    A claim over the limit used to be refused, and the retry was sometimes never
    made, leaving the old claim standing. A one-line claim is now stored cut and
    the result says exactly what was kept; the empty note means nothing was cut.
    """
    if claim is None or len(claim.strip()) <= MAX_CLAIM_CHARS:
        return claim, ""
    cut = cut_claim(claim)
    if len(cut) == len(claim.strip()):
        return claim, ""  # a wrapped claim: left for the validation to refuse
    return cut, (
        f"The claim was {len(claim.strip())} characters, over the "
        f"{MAX_CLAIM_CHARS} limit, so it was stored cut to: {cut!r}. "
        "[SYSTEM SUGGESTION]: if the cut lost meaning, Remember again with a "
        f"claim of at most {MAX_CLAIM_CHARS} characters and move the rest to "
        "`body`."
    )


def _is_write_report(result: str) -> bool:
    """Whether *result* reports a write that happened, not a refusal."""
    return result.startswith(("Remembered", "Appended"))


def _resolve_kind(kind: str | None, id: str) -> str | None:
    """The kind asked for; an omitted one on a date lands on the diary.

    A date names a diary entry and nothing else, so a revision that omits `kind`
    lands on the day rather than being refused as a fact id.
    """
    if kind is not None:
        return kind.strip().lower()
    return KIND_DIARY if date_error(id) is None else None


def _not_a_diary_error(
    wanted_kind: str | None,
    body_mode: str | None,
    body_digest: str | None,
) -> str | None:
    """Why a diary-only argument was sent to something that is not a diary.

    A fact's body is evidence about one subject, replaced as a whole, so neither
    argument has anything to act on; ignoring one in silence would tell the caller
    its write happened the way it asked.
    """
    if wanted_kind == KIND_DIARY:
        return None
    for argument, value in (("body_mode", body_mode), ("body_digest", body_digest)):
        if value is not None:
            return (
                f"`{argument}` governs a diary body only: a fact's body is "
                "evidence about one subject and is replaced as a whole, with "
                "nothing to check it against. [SYSTEM SUGGESTION]: re-send "
                "without it; nothing was written."
            )
    return None


def _diary_argument_error(
    pin: bool | None,
    body_mode: str | None,
    body: str | None,
    body_digest: str | None,
    cues: list[str] | None = None,
    closed_set: bool | None = None,
    when: list[str] | None = None,
    until: str | None = None,
) -> str | None:
    """Why these arguments do not fit a diary write, or ``None``.

    A digest names the page a rewrite replaces. An append is already measured
    against the day as it stands, inside the lock, so it cannot lose a paragraph
    and it has nothing to check a digest against. A day is not a set of members:
    `cues` and `closed_set` name the parts of a fact, and a diary write that sent
    them asked for something this file cannot be.
    """
    if pin is not None:
        return (
            "A diary entry never enters the core, so `pin` does not apply to one. "
            "[SYSTEM SUGGESTION]: re-send without it; nothing was written."
        )
    problem = _body_mode_error(body_mode, body)
    if problem:
        return f"{problem} [SYSTEM SUGGESTION]: nothing was written."
    if body_digest is not None and _should_append(body_mode):
        return (
            "`body_digest` names the body a rewrite replaces; an append is "
            "measured against the day as it stands. [SYSTEM SUGGESTION]: "
            "re-send without it; nothing was written."
        )
    for argument, value in (("cues", cues), ("closed_set", closed_set)):
        if value is not None:
            return (
                f"`{argument}` names the members of a fact, and a diary entry is "
                "a day — a day has no list of names. [SYSTEM SUGGESTION]: re-send "
                "without it; nothing was written."
            )
    for argument, value in (("when", when), ("until", until)):
        if value is not None:
            return (
                f"`{argument}` schedules or expires a fact, and a diary entry is "
                "a day — a day cannot take it. [SYSTEM SUGGESTION]: re-send "
                "without it; nothing was written."
            )
    return None


def _should_append(body_mode: str | None) -> bool:
    """Whether *body_mode* asks for the paragraph to be added to the page."""
    return (body_mode or "").strip().lower() == BODY_APPEND


def _body_mode_error(body_mode: str | None, body: str | None) -> str | None:
    """Why *body_mode* cannot govern this write, or ``None``."""
    if body_mode is None:
        return None
    mode = body_mode.strip().lower()
    if mode not in BODY_MODES:
        return (
            f"`body_mode` is {BODY_REPLACE!r} (replace the body) or "
            f"{BODY_APPEND!r} (append to it); {body_mode!r} is neither."
        )
    if mode == BODY_APPEND and not (body or "").strip():
        return "An append has nothing to append: `body` is empty."
    return None
