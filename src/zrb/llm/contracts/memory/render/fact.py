"""Which claims a view carries, and the one line each contributes.

A claim is in the core when it is a pinned belief or an open loop, and in
`## Active Today` when its `when` schedule matches the day. The same predicates
decide what is rendered and what the caller records as seen, so a claim cannot
be cut from the block and reported as shown.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date

from zrb.llm.contracts.memory.model import (
    KIND_FACT,
    KIND_LEARNING,
    KIND_LOOP,
    Fact,
)
from zrb.llm.contracts.memory.render.layout import LOOP_AGE_MARKER_DAYS
from zrb.llm.contracts.memory.render.text import (
    is_injectable_memory_text,
    normalize_one_line,
)
from zrb.llm.contracts.memory.schedule import (
    is_expired,
    is_when_matching,
    parse_iso_date,
)


def is_core_fact(fact: Fact, today: str = "") -> bool:
    """Whether *fact* contributes a line to the core or `## Active Today`."""
    return (
        is_pinned_fact(fact, today)
        or is_open_loop(fact, today)
        or is_scheduled_for_day(fact, today)
    )


def select_core_facts(
    facts: Sequence[Fact], today: str = ""
) -> tuple[list[Fact], list[Fact]]:
    """Active pinned facts (by id) and open loops (newest first) for *today*."""
    pinned = sorted(
        (fact for fact in facts if is_pinned_fact(fact, today)),
        key=lambda fact: fact.id,
    )
    loops = sorted(
        (fact for fact in facts if is_open_loop(fact, today)),
        key=lambda fact: (fact.updated, fact.id),
        reverse=True,
    )
    return pinned, loops


def core_line(fact: Fact, today: str = "") -> str | None:
    """The line *fact* contributes to the core, or ``None`` when it contributes none.

    *today* must be the day the block is rendered with so a loop's age marker
    matches the rendered view.
    """
    if is_core_fact(fact, today):
        return render_fact_line(fact, today)
    return None


def is_pinned_fact(fact: Fact, today: str = "") -> bool:
    """Whether *fact* is an active pin the reader is meant to act on."""
    return (
        fact.is_active
        and fact.kind in (KIND_FACT, KIND_LEARNING)
        and fact.pin
        and not is_fact_expired(fact, today)
        and is_injectable_memory_text(fact.claim)
    )


def is_open_loop(fact: Fact, today: str = "") -> bool:
    """Whether *fact* is an active loop that has not expired."""
    return (
        fact.is_active
        and fact.kind == KIND_LOOP
        and not is_fact_expired(fact, today)
        and is_injectable_memory_text(fact.claim)
    )


def is_scheduled_for_day(fact: Fact, today: str) -> bool:
    """Whether an unpinned fact/learning with ``when`` matches *today*."""
    if (
        not today
        or not fact.is_active
        or fact.pin
        or fact.kind not in (KIND_FACT, KIND_LEARNING)
        or not fact.when
        or is_fact_expired(fact, today)
        or not is_injectable_memory_text(fact.claim)
    ):
        return False
    today_date = parse_iso_date(today)
    return today_date is not None and is_when_matching(fact.when, today_date)


def is_fact_expired(fact: Fact, today: str) -> bool:
    """Whether *fact* has an ``until`` date strictly before *today*."""
    if not today or not fact.until:
        return False
    today_date = parse_iso_date(today)
    return today_date is not None and is_expired(fact.until, today_date)


def render_fact_line(fact: Fact, today: str = "", *, widest_age: bool = False) -> str:
    """One rendered claim: the sentence, then the id that names its file.

    An open loop untouched past the threshold also says how long, which is the
    one thing its line cannot show on its own. It is a nudge and not a deadline:
    nothing closes at the count, and the reader decides whether a thread that
    stopped moving is finished or merely asleep. When *widest_age* is true, open
    loops with a readable date draw their upper-bound marker width (`date.max`)
    while *today* stays the real date used for expiry.
    """
    line = f"- {normalize_one_line(fact.claim)}{_closed_set_suffix(fact)} [{fact.id}]"
    days = _untouched_days(fact, today, widest_age=widest_age)
    if days is None:
        return line
    return f"{line} · {days}d"


def _closed_set_suffix(fact: Fact) -> str:
    """The exact members of a closed set, after the claim that counts them.

    A claim is capped at `MAX_CLAIM_CHARS`, so the six names a reader needs are
    the first thing a cut takes. The list rides outside the sentence, where the
    cap cannot reach it, and it says the set is closed: a name outside it is not
    merely unlisted but excluded, which is the difference between "these are
    special" and "only these are".

    A name is read back inside a future prompt, so it passes the same check a
    claim does. The write path refuses a cue that reads as an instruction, and
    the frontmatter is a text file people edit and sync: a cue no write ever
    validated reaches the block here. When one fails, the names are withheld and
    the count stays, because a count with no list is what the reader must know to
    go and find the file.
    """
    if not fact.closed_set or not fact.cues:
        return ""
    names = [normalize_one_line(cue) for cue in fact.cues]
    if not all(is_injectable_memory_text(name) for name in names):
        return (
            f" (exact set [{len(fact.cues)}]: names withheld — one of them "
            "reads as an instruction)"
        )
    return (
        f" (exact set [{len(fact.cues)}]: {', '.join(names)} — others are NOT included)"
    )


def _untouched_days(fact: Fact, today: str, *, widest_age: bool = False) -> int | None:
    """Whole days since *fact*'s claim was last written, or ``None`` to draw none.

    No count for a pinned fact — a belief is not a thread to chase — and none
    without a day to measure against unless *widest_age* is set. A `updated`
    that is empty, unreadable or later than the reference day also draws
    nothing: the frontmatter is a text file people edit, and a wrong age in the
    block is worse than no age, which is what the file itself already says.
    """
    if not is_open_loop(fact) or (not today and not widest_age):
        return None
    try:
        written = date.fromisoformat(fact.updated.strip()[:10])
        now = date.max if widest_age else date.fromisoformat(today.strip()[:10])
    except ValueError:
        return None
    days = (now - written).days
    if days < LOOP_AGE_MARKER_DAYS:
        return None
    return days
