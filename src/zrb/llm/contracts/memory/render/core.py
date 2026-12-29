"""The core: pinned beliefs under `## Always`, open loops under `## Open loops`.

Diary entries never reach it — a day is a page, not a standing belief — and a
retired fact leaves it, which is what makes `forget` visible in the next prompt
rather than only in the file.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from zrb.llm.contracts.memory.model import Fact
from zrb.llm.contracts.memory.render.fact import (
    is_fact_expired,
    is_open_loop,
    is_pinned_fact,
    render_fact_line,
)
from zrb.llm.contracts.memory.render.layout import (
    ALWAYS_HEADING,
    LOOPS_HEADING,
    WIDEST_AGE_DAY,
)
from zrb.llm.contracts.memory.render.text import cut_lines, render_section


@dataclass(frozen=True)
class CoreBudget:
    """What the core costs, and what the cap kept out of the block.

    ``chars`` is the rendered core *before* the cap, so an overflowed store
    reports a figure above ``cap`` — the deficit rather than a truncated size.
    ``cut`` is the actionable half: a percentage says how close the edge is, and
    the count says what is already over it.
    """

    chars: int
    cap: int
    pinned: int
    loops: int
    cut: int


def core_budget(facts: Sequence[Fact], cap: int, today: str = "") -> CoreBudget:
    """The core as it renders, and as the cap leaves it.

    A claim counts as cut when its own line is not among the lines the cap kept —
    the same membership rule the caller uses to record what the block showed, so
    the number reported to the model is the number the delta will catch up on.
    *today* is the same day the caller rendered with, because a loop's line
    depends on it and two renders that disagree would miscount every loop.
    """
    pinned = [fact for fact in facts if is_pinned_fact(fact, today)]
    loops = [fact for fact in facts if is_open_loop(fact, today)]
    rendered = render_core(facts, today)
    kept = set(cut_lines(rendered, cap).splitlines())
    return CoreBudget(
        chars=len(rendered),
        cap=cap,
        pinned=len(pinned),
        loops=len(loops),
        cut=sum(
            1 for fact in (*pinned, *loops) if render_fact_line(fact, today) not in kept
        ),
    )


def render_core(facts: Sequence[Fact], today: str = "") -> str:
    """Projected core: pinned facts under `## Always`, open loops under `## Open loops`.

    *today* is an ISO day, and an open loop untouched for longer than
    `LOOP_AGE_MARKER_DAYS` says how many days that is. It is a parameter rather
    than a call to `date.today()` so a render stays a pure function of its
    arguments: the tests pin bytes. The count is derived from the claim's own
    `updated` and never stored, so it cannot disagree with the file beside it. A
    caller deciding the cap measures `render_widest_core`, since an age only
    grows.
    """
    return _render_core_with_headings(facts, today, ALWAYS_HEADING, LOOPS_HEADING)


def render_widest_core(
    facts: Sequence[Fact],
    as_of_day: str = "",
    *,
    always_heading: str = ALWAYS_HEADING,
    loops_heading: str = LOOPS_HEADING,
) -> str:
    """The core drawn on its latest day: the widest this store can ever render.

    An age marker is drawn from the day of the render rather than stored, so
    today's render is the *smallest* the core will ever be, and a cap measured
    against it accepts a write the block cuts a week later — when nothing is
    measuring and the claim is gone, with no delta to say so. Drawing every
    aging loop's marker at once, on the last day the calendar can name, makes the
    measure an upper bound rather than a snapshot: no renderable day is later,
    so no marker can be wider, and a write that fits here still fits however long
    its claim is carried. A pinned fact draws no marker, so a store of beliefs
    costs the same either way.

    When *as_of_day* is given, claims already past their ``until`` expiry date on
    that day are excluded before measuring so expired claims do not block writes,
    while claims expiring in the future still count against the cap today.

    This is a measure, not a view. The ages in it are nobody's today, so what a
    caller injects stays `render_core` / `render_scoped_core_view` with the real
    day.
    """
    live = [fact for fact in facts if not is_fact_expired(fact, as_of_day)]
    if always_heading == ALWAYS_HEADING and loops_heading == LOOPS_HEADING:
        return render_core(live, WIDEST_AGE_DAY)
    return _render_core_with_headings(
        live, WIDEST_AGE_DAY, always_heading, loops_heading
    )


def _render_core_with_headings(
    facts: Sequence[Fact],
    today: str,
    always_heading: str,
    loops_heading: str,
) -> str:
    pinned = sorted(
        (fact for fact in facts if is_pinned_fact(fact, today)),
        key=lambda fact: fact.id,
    )
    loops = sorted(
        (fact for fact in facts if is_open_loop(fact, today)),
        key=lambda fact: (fact.updated, fact.id),
        reverse=True,
    )
    blocks: list[str] = []
    if pinned:
        blocks.append(
            render_section(always_heading, [render_fact_line(fact) for fact in pinned])
        )
    if loops:
        blocks.append(
            render_section(
                loops_heading, [render_fact_line(fact, today) for fact in loops]
            )
        )
    return "\n\n".join(blocks)
