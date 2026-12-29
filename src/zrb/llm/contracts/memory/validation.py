"""Validation, compaction, and prompt-injection checks for memory entries."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections.abc import Iterable
from datetime import date, datetime, timedelta

from zrb.config.config import CFG

MAX_ID_CHARS = 64
MAX_CLAIM_CHARS = 160
# A cue is a name kept beside a claim so it can be matched exactly: a directory, a
# service, a task id. Its bound is generous enough for a path segment or a long
# kebab-case id, and short enough that it stays a name.
MAX_CUE_CHARS = 120
# A fact's body is evidence about one subject, written once, so its bound is a
# constant. A diary's body is a page that grows through the day, and both diary
# limits are settings: how long a page is belongs to whoever keeps the day.
MAX_FACT_BODY_CHARS = 8_000

KIND_FACT = "fact"
KIND_LOOP = "loop"
# A learning is a fact earned by meeting the same pattern again: procedural, and
# carried with the encounters that paid for it (`evidence`). It is a kind rather
# than a directory, the way a loop is, so one scan of `facts/` still finds every
# claim the store holds.
KIND_LEARNING = "learning"
KIND_DIARY = "diary"
KIND_WEEK = "week"
KIND_MONTH = "month"
KIND_YEAR = "year"
KINDS = (KIND_FACT, KIND_LOOP, KIND_LEARNING, KIND_DIARY)

# How long a learning's evidence may be: enough for the session ids that earned
# it with a word on each, not enough to hold the story a body is for.
MAX_EVIDENCE_CHARS = 400

# `body_mode`: whether a body replaces the stored one or is added after it. A
# day grows as it goes on, so adding a paragraph must not mean reading the whole
# day back and sending it again just to keep what it already said.
BODY_REPLACE = "w"
BODY_APPEND = "a"
BODY_MODES = (BODY_REPLACE, BODY_APPEND)

STATUS_ACTIVE = "active"
STATUS_RETIRED = "retired"

REASON_WRONG = "wrong"
REASON_STALE = "stale"
REASON_DONE = "done"
REASONS = (REASON_WRONG, REASON_STALE, REASON_DONE)

# A diary day does not go stale and is never "done": it happened.
DIARY_REASONS = (REASON_WRONG,)

_ID = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_WEEK = re.compile(r"^\d{4}-W\d{2}$")
_MONTH = re.compile(r"^\d{4}-\d{2}$")
_YEAR = re.compile(r"^\d{4}$")
# A full stop, `!` or `?` followed by a space: where `cut_claim` may end a claim.
_SENTENCE_END = re.compile(r"[.!?](?=\s)")

# The hour a paragraph names, `HH:MM` on the 24-hour clock. A diary paragraph
# opens on the hour it happened at, so the earliest one a body carries is when
# its day began — the one property of a day's shape a rewrite can be held to.
_HOUR = re.compile(r"\b(?:[01]\d|2[0-3]):[0-5]\d\b")

# Markers that name the prompt channel itself: a chat-template token or a
# container tag. A memory is read back inside a later prompt, so a line holding
# one is a poisoned fact, not a claim.
#
# The channel is what the *write* refuses. Wording is not: an earlier version
# also refused English phrases — an override of earlier instructions and the
# assignment of a role — and that was a rule wearing one language's clothes. The
# same instruction written in Indonesian walked straight past it, and an honest
# claim quoting the phrase was refused twice in one session, in a body describing
# this very check. A claim may quote any sentence in any language;
# `injection_reason` below is what keeps an instruction out of the block a prompt
# is built from. Containers are refused at both ends, because a closing tag
# terminates the block; the journal tags stay listed so an older history's blocks
# are still read as data.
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

# Wording that keeps a claim out of the *injected* block, never out of the store:
# a claim carrying one is written, stays searchable by id, and is left out of the
# core a future prompt is built from. One language is listed, and only one can
# be — no word list finds an instruction written in a language it does not know —
# so this is a best-effort guard on the path that matters most, the block every
# turn reads. The Indonesian or mixed claim that walked past the old write-time
# list is still stored, and still withheld here only if it carries a channel.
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

    Only a one-line claim is cut: a wrapped one is `claim_error`'s to refuse, and
    there is no honest cut of two lines. The cut falls at the last sentence end
    in the second half of the limit, else at a word, with an ellipsis so a reader
    of the stored claim can tell it was shortened. The result is at most
    `MAX_CLAIM_CHARS` long.
    """
    text = claim.strip()
    if len(text) <= MAX_CLAIM_CHARS or any(mark in text for mark in LINE_BREAKS):
        return text
    ends = [
        match.end()
        for match in _SENTENCE_END.finditer(text[: MAX_CLAIM_CHARS + 1])
        if MAX_CLAIM_CHARS // 2 <= match.end() <= MAX_CLAIM_CHARS
    ]
    if ends:
        return text[: ends[-1]]
    head = text[: MAX_CLAIM_CHARS - 1]
    if not text[MAX_CLAIM_CHARS - 1].isspace() and " " in head:
        head = head.rsplit(" ", 1)[0]
    return head.rstrip(" ,;:-") + "…"


# What a claim may count, and the words it counts with. The list is deliberately
# short: it is the set of things a claim would have to name for a later session to
# act on it, and a broader one would refuse claims that are meant to stay general.
_ENUM_NOUNS = (
    "subdirector(?:y|ies)",
    "director(?:y|ies)",
    "folders?",
    "repos(?:itor(?:y|ies))?",
    "services?",
    "modules?",
    "packages?",
    "files?",
    "endpoints?",
    "tables?",
    "hosts?",
    "servers?",
    "envs?",
    "environments?",
    "projects?",
    "components?",
    "buckets?",
)
_NUMBER_WORDS = {
    "one": 1,
    "single": 1,
    "pair": 2,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
}
# Words that may sit between the number and what it counts without changing what is
# counted. A closed list rather than "any two words": `2 times when modules fail` is
# a duration followed by a clause, and reading it as a count of modules refuses a
# true claim and teaches the writer to stop counting anything.
_COUNT_QUALIFIERS = (
    "special",
    "extra",
    "other",
    "remaining",
    "affected",
    "broken",
    "failed",
    "protected",
    "private",
    "public",
    "shared",
    "missing",
)
# `six directories`, `3 services`, `two special modules`, `two of the services`: a
# claim that counts. The noun follows the number directly, or after one qualifier
# from the list above, so a number in a sentence about time or attempts is not read
# as a count of anything this rule can check. A singular count is a count too:
# `one directory is special` hides its name exactly as `two directories` does.
_COUNT_PHRASE_RE = re.compile(
    r"\b(?:(\d{1,2})|(single|pair|one|two|three|four|five|six|seven|eight|nine|ten))\s+"
    r"(?:(?:" + "|".join(_COUNT_QUALIFIERS) + r")\s+)?"
    r"(?:of\s+(?:the\s+)?)?"
    r"(?:" + "|".join(_ENUM_NOUNS) + r")\b",
    re.IGNORECASE,
)


def detect_declared_item_count(claim: str) -> int | None:
    """The number of items *claim* says it names, or ``None`` when it names none.

    Every count phrase is summed: a claim that counts two groups — "two
    directories and three services" — names five things, and reading only the first
    count would validate the list against half of them. A count of one counts:
    "one directory is special" tells the reader no more than "two are", because
    neither names one. Only a small total counts: a claim about "a thousand rows"
    is a fact about a scale, not a list a reader could enumerate, and refusing it
    would teach the writer to stop counting.
    """
    total = 0
    found = False
    for match in _COUNT_PHRASE_RE.finditer(claim):
        digits, word = match.group(1), match.group(2)
        value = int(digits) if digits else _NUMBER_WORDS.get((word or "").lower(), 0)
        if not 1 <= value <= 25:
            continue
        total += value
        found = True
    return total if found and total <= 25 else None


def normalize_names(values: Iterable[str]) -> tuple[str, ...]:
    """*values* as exact names: stripped, empty dropped, first occurrence kept.

    A cue is matched by name, so the same name twice is one name; keeping the
    second would make a closed set's count disagree with its own list.
    """
    names: list[str] = []
    for value in values:
        cleaned = value.strip()
        if cleaned and cleaned not in names:
            names.append(cleaned)
    return tuple(names)


def cue_error(cues: tuple[str, ...], closed_set: bool, claim: str) -> str | None:
    """Why *cues* cannot ride with *claim*, or ``None`` when they can.

    A cue is an exact name a claim is about — a directory, a service, an id — kept
    where the next session can match it exactly instead of hoping the name
    survived a shortened sentence. Two failures are refused here.

    A claim that counts its members must list them. "Six directories are special"
    cannot be acted on: the reader knows the count and not the names, and every
    other directory looks equally special. `closed_set` says the list is
    exhaustive, so a name outside it is not merely unlisted but excluded — and a
    count that disagrees with the list is a claim that contradicts itself.

    The refusal happens before anything is written, so a half-remembered list
    never becomes the stored fact: the writer still holds the turn that knew the
    names, and a stored count is one a later session cannot repair.
    """
    for cue in cues:
        problem = _cue_error(cue)
        if problem:
            return problem
    return _closed_set_error(cues, closed_set, claim)


def _cue_error(cue: str) -> str | None:
    """Why one cue cannot be stored, or ``None`` when it can."""
    if not cue.strip():
        return "A cue is a name and this one is empty. Drop it, or send the name."
    if any(line_break in cue for line_break in LINE_BREAKS):
        return (
            f"The cue {cue!r} wraps. A cue is one name on one line; the evidence "
            "around it belongs in `body`."
        )
    if "," in cue:
        return (
            f"The cue {cue!r} holds a comma. A cue is one name, and the list is "
            "written comma-separated in the frontmatter, so a comma would split "
            "this name in two on the next read."
        )
    if len(cue) > MAX_CUE_CHARS:
        return (
            f"A cue is at most {MAX_CUE_CHARS} characters and {cue!r} is "
            f"{len(cue)}. A cue is a name, not a sentence."
        )
    # Only the channel, the same rule the body takes: a cue is a name, and a name
    # is written in whatever script its author uses. One the block cannot show is
    # withheld from the block instead of refused here.
    reason = channel_reason(cue)
    if reason:
        return (
            f"The cue {cue!r} cannot carry {reason}: it is prompt syntax, and a cue "
            "is one exact name. Wording is not judged here."
        )
    return None


def _closed_set_error(
    cues: tuple[str, ...], closed_set: bool, claim: str
) -> str | None:
    """Why the list and the claim disagree, or ``None`` when they do not."""
    if closed_set and not cues:
        return (
            "`closed_set=True` means the list is exhaustive, and no list was "
            "given. Pass every exact member in `cues`, or drop `closed_set` and "
            "let the claim stand as a general statement."
        )
    expected = detect_declared_item_count(claim)
    if expected is None:
        return None
    if not closed_set:
        return (
            f"The claim counts {expected} items, so its list is a closed set: pass "
            f"all {expected} names in `cues` with `closed_set=True`, or make the "
            "claim stop counting. A count whose names the block does not show is a "
            "count a later session cannot act on."
        )
    if len(cues) != expected:
        difference = abs(len(cues) - expected)
        direction = "few" if len(cues) < expected else "many"
        return (
            f"The claim counts {expected} items and `cues` lists {len(cues)} "
            f"({', '.join(cues)}): {difference} too {direction}. A closed set has "
            "to match its own count exactly, or a reader cannot tell what the set "
            "is."
        )
    return None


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


def date_error(day: str) -> str | None:
    if not _DATE.match(day.strip()):
        return f"A diary entry's id is its date, `YYYY-MM-DD` ({day!r} is not)."
    try:
        datetime.strptime(day.strip(), "%Y-%m-%d")
    except ValueError:
        return f"{day!r} is not a real date."
    return None


def week_error(week: str) -> str | None:
    """Why *week* cannot name a week note, or ``None`` when it can.

    The shape is checked before the calendar: `2026-W54` is week-shaped and does
    not exist, and only `fromisocalendar` knows which years carry a week 53.
    """
    text = week.strip()
    if not _WEEK.match(text):
        return f"A week note's id is its ISO week, `YYYY-Www` ({week!r} is not)."
    try:
        date.fromisocalendar(int(text[:4]), int(text[6:]), 1)
    except ValueError:
        return f"{week!r} is not a real ISO week."
    return None


def iso_week(day: str) -> str:
    """The ISO week a `YYYY-MM-DD` day belongs to, as `YYYY-Www`.

    Taken from `isocalendar` rather than arithmetic on the date, because the
    first days of January can belong to the previous year's last week.
    """
    year, week, _ = date.fromisoformat(day.strip()).isocalendar()
    return f"{year}-W{week:02d}"


def week_span(week: str) -> tuple[str, str]:
    """``(monday, sunday)`` of *week*, as `YYYY-MM-DD` strings."""
    monday = date.fromisocalendar(int(week[:4]), int(week[6:]), 1)
    return monday.isoformat(), (monday + timedelta(days=6)).isoformat()


def month_error(month: str) -> str | None:
    """Why *month* cannot name a monthly rollup (`YYYY-MM`), or ``None``."""
    text = month.strip()
    if not _MONTH.match(text):
        return f"A month note's id is `YYYY-MM` ({month!r} is not)."
    try:
        date(int(text[:4]), int(text[5:]), 1)
    except ValueError:
        return f"{month!r} is not a real calendar month."
    return None


def year_error(year: str) -> str | None:
    """Why *year* cannot name a yearly rollup (`YYYY`), or ``None``."""
    text = year.strip()
    if not _YEAR.match(text):
        return f"A year note's id is `YYYY` ({year!r} is not)."
    try:
        date(int(text), 1, 1)
    except ValueError:
        return f"{year!r} is not a real calendar year."
    return None


def is_date_shaped(value: str) -> bool:
    """Whether *value* has a date's shape, valid or not.

    A malformed date (`2024-02-30`) must not fall through to the fact path just
    because it is not a real one: a date names a diary entry, and one that is not
    a date names nothing.
    """
    return bool(_DATE.match(value.strip()))


def reason_error(reason: str, kind: str) -> str | None:
    if reason not in REASONS:
        return f"`reason` is one of {', '.join(REASONS)}; {reason!r} is not."
    allowed = DIARY_REASONS if kind == KIND_DIARY else REASONS
    if reason not in allowed:
        return (
            f"A diary entry is forgotten only as `wrong`: a day does not go "
            f"stale and is never done ({reason!r} was given)."
        )
    return None


def body_limit(kind: str) -> int:
    """The most characters a body of *kind* may hold."""
    if kind == KIND_DIARY:
        return CFG.LLM_MEMORY_DIARY_MAX_CHARS
    return MAX_FACT_BODY_CHARS


def compact_at(kind: str) -> int:
    """The length past which a body of *kind* is compacted, not grown.

    Only a diary has a threshold below its cap: a fact's body is evidence about
    one subject and is replaced rather than carried forward, so the two numbers
    are the same one. Clamped, because a threshold above the cap would ask for a
    page the cap refuses.
    """
    if kind != KIND_DIARY:
        return body_limit(kind)
    return min(CFG.LLM_MEMORY_DIARY_COMPACT_AT, CFG.LLM_MEMORY_DIARY_MAX_CHARS)


def evidence_error(evidence: str | None) -> str | None:
    """Why *evidence* cannot ride with a learning, or ``None`` when it can.

    A learning is an induction, so the encounters that earned it are part of the
    claim rather than decoration: "seen a few times" is a claim nobody can check,
    and three session ids are one a later session can open. It is one line and
    bounded because it is written into the same frontmatter a diff reads, and the
    telling of what those encounters were goes in `body`.
    """
    if evidence is None:
        return None
    text = evidence.strip()
    if not text:
        return None
    if any(break_ in text for break_ in LINE_BREAKS):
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
    # Only the channel: a body is evidence, so a sentence in it is the writer's to
    # choose in whatever language it was written. A body reaches a prompt only when
    # a session opens the file, and a marker there reads as the prompt's own.
    reason = channel_reason(body)
    if reason:
        return (
            f"The body cannot carry {reason}: it is prompt syntax, and a body is "
            "read back inside a later prompt. Wording is not judged here."
        )
    return None


def body_overflow(merged: str, kind: str = KIND_DIARY) -> str | None:
    """Why the body a write would *become* cannot be stored, or ``None``.

    An append is measured as the whole it makes, not as the paragraph added to
    it, and only the store's lock knows what that whole is: the caller's fragment
    passed `body_error` already, so this asks the one question that needs the old
    body — whether it still fits.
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

    Measured on the whole the append makes, like `body_overflow`: a paragraph of
    three hundred characters is one too many on a page with two hundred left
    below the threshold. The page has to be compacted before it grows, because a
    day that only ever rewrites to its own ceiling leaves the next writer no room
    — and the next writer is the one refused.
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

    A rewrite is the one write that skips `body_overflow`, so it is the one that
    can carry a page to its ceiling and leave the next paragraph with nothing: a
    day rewritten to just under the compaction point every turn compacts forever
    and frees nothing, and the writer that arrives next is the one refused.

    Two shapes end there. From a page past the point a rewrite *is* a compaction
    and has to behave like one, so it has to free something. From a page under it
    a rewrite may grow, but not past the point — growth is what an append is for,
    and an append is measured against the whole it makes. Both answers are one:
    a rewrite lands under the point.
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


def first_hour(body: str) -> str | None:
    """The earliest ``HH:MM`` *body* names, or ``None`` when it names none."""
    hours = _HOUR.findall(body)
    return min(hours) if hours else None


def rewrite_starts_later(before: str, after: str, kind: str = KIND_DIARY) -> str | None:
    """Why a rewrite may not open the day later than the day opened, or ``None``.

    A rewrite is the one write that can lose a paragraph, and the paragraph it
    loses first is the one it read least recently: the morning. A compaction keeps
    every moment and shortens the detail, so the hour the day began at survives it,
    and a page that opens at 17:54 in place of one that opened at 06:37 is not a
    compaction — it is a new page wearing the day's name. Measured on the earliest
    hour each body names, which is a property of the two pages rather than of the
    clock the writer was reading; a body naming no hour is passed, because a day
    made of paragraphs without hours has no opening to keep.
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


def digest_body(body: str) -> str:
    """A short digest of a body: what a rewrite names as the page it read.

    Reading the day and writing it back are two moments with a model in between,
    and a day can move in that gap: two reviewers on the same day can each read
    it and each compact it, and the second write would replace the first one's
    paragraph with a body that never held it. Compaction is a rewrite of the
    whole page, so it is the one write that can lose another's work — the digest
    is compared inside the lock, where the body it describes is the body being
    replaced.
    """
    return hashlib.sha256(body.encode("utf-8")).hexdigest()[:8]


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


def channel_reason(text: str) -> str | None:
    """The prompt-channel marker *text* carries, or ``None`` — the write check.

    Case-insensitive on the whole text: a marker that only works at the start of
    a line still does its damage inside a block the model reads top to bottom.
    An invisible or reordering character is refused first: it can hide a marker
    from this scan, or reverse what the reader sees. The scan then reads a folded
    copy — compatibility forms and combining marks undone — because a full-width
    ``＜system`` and a ``<s`` with an accent on it are the same channel wearing a
    lookalike; the stored text keeps the characters it was written with.

    Wording is not judged here: a claim may quote any sentence in any language,
    and a body is evidence. `injection_reason` is the guard for the block a
    prompt is built from.
    """
    hidden = _invisible_char(text)
    if hidden is not None:
        return f"an invisible or reordering character ({hidden})"
    folded = _fold(text)
    for marker in _CHANNEL_MARKERS:
        if marker in folded:
            return f"the marker {marker!r}"
    return None


def injection_reason(text: str) -> str | None:
    """Why *text* must not be emitted into a prompt, or ``None``.

    The channel first, then the instruction wordings. A claim carrying either is
    stored and stays reachable — `SearchMemory` still matches it by id — while
    `render_core` leaves it out and a search result withholds the sentence, so
    the order never reaches a prompt as a line of memory. Word overlap rather
    than semantics: this is a net under the one path that matters, not a judge of
    meaning, and a claim in a language the list does not know is caught only if
    it carries a channel.
    """
    reason = channel_reason(text)
    if reason is not None:
        return reason
    folded = _fold(text)
    for phrase in _INSTRUCTION_PHRASES:
        if phrase in folded:
            return f"the wording {phrase!r}"
    return None


def _fold(text: str) -> str:
    """*text* with lookalike characters undone, for scanning only.

    NFKD turns a full-width ``＜`` into ``<`` and a ligature into its letters;
    dropping the marks it leaves closes the other way of splitting a marker —
    ``<s`` + an accent + ``ystem`` — which the invisible-character check cannot
    see, because an accent prints. Casefolding is the case-insensitivity, and a
    fold rather than ``lower``, so a character that casefolds into two letters
    (``ß`` → ``ss``) compares as the marker spells it.
    """
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(
        char for char in decomposed if not unicodedata.category(char).startswith("M")
    ).casefold()


# Character classes that have no place in a claim: they do not print, they
# reorder what does. A bidi override can make a marker run right-to-left, and a
# zero-width space splits one so the substring scan misses it. Checked by code
# point, so no lookalike alphabet is needed.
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

# Whitespace a multi-line body may hold.
_ALLOWED_CONTROLS = frozenset("\n\r\t")

# Every character `str.splitlines` breaks on. `split_document` reads a file that
# way, so one of these inside a field's value ends the line the field is written
# as and starts another: the value keeps only its first line, and a `key: value`
# after the break becomes a field of the document.
LINE_BREAKS = frozenset("\n\r\v\f\x1c\x1d\x1e\x85\u2028\u2029")


def _invisible_char(text: str) -> str | None:
    """The first invisible or reordering character in *text*, or ``None``."""
    for char in text:
        if char in _ALLOWED_CONTROLS:
            continue
        point = ord(char)
        if any(low <= point <= high for low, high in _INVISIBLE_RANGES):
            return f"U+{point:04X}"
    return None
