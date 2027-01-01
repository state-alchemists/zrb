"""The core fitted to a cap: pins whole, open loops in a rotating window.

`## Active Today` is appended on what is left, inside the same cap, so the block
never grows past the number the caller measured against.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from zrb.llm.contracts.memory.model import Fact
from zrb.llm.contracts.memory.render.core import CoreBudget
from zrb.llm.contracts.memory.render.fact import (
    is_scheduled_for_day,
    render_fact_line,
    select_core_facts,
)
from zrb.llm.contracts.memory.render.layout import (
    ACTIVE_TODAY_HEADING,
    ALWAYS_HEADING,
    LOOPS_HEADING,
)
from zrb.llm.contracts.memory.render.text import cut_lines, render_section


@dataclass(frozen=True)
class CoreView:
    """The core as a capped block can afford it: pins whole, loops in a window.

    ``text`` is what the block shows. ``shown`` and ``hidden`` are the loops the
    window did and did not reach, in the order the window walked them, so a caller
    can report what it left out and rotate from where it stopped. ``pin_chars``
    is what the pinned tier costs, which is the figure that explains an empty
    window when the pins alone overflow the cap.
    """

    text: str
    pins: tuple[Fact, ...]
    pins_cut: int
    shown: tuple[Fact, ...]
    hidden: tuple[Fact, ...]
    pin_chars: int
    cap: int
    scheduled_shown: tuple[Fact, ...] = ()
    scheduled_hidden: tuple[Fact, ...] = ()
    is_pin_starved: bool = False

    @property
    def shown_ids(self) -> tuple[str, ...]:
        """Claim ids delivered by this view across pins, loops and Active Today."""
        return tuple(
            fact.id for fact in (*self.pins, *self.shown, *self.scheduled_shown)
        )


def render_core_view(
    facts: Sequence[Fact],
    cap: int,
    today: str = "",
    offset: int = 0,
    *,
    always_heading: str = ALWAYS_HEADING,
    loops_heading: str = LOOPS_HEADING,
    include_scheduled: bool = True,
) -> CoreView:
    """The core fitted to *cap*, with the pinned tier reserved and loops rotating.

    Two tiers, two rules. A pinned claim is a belief the reader is meant to act on,
    so it is never a candidate for eviction: the tier is rendered whole and the
    loops live on what is left. That is the difference from a flat cut, where a
    busy week of loops could push a pin out and nothing would say so.

    Open loops past that reserve are *rotated*, not dropped. Cutting oldest-first
    hides the threads that have waited longest — the ones that most need moving —
    so the window starts at *offset* instead and takes what fits. A loop too long
    for the remaining room is skipped rather than ending the window, because one
    oversized line must not hide the eight short ones behind it; it stays in
    ``hidden``, and the note names it, so a permanent overflow is visible instead
    of silent.

    *offset* is a caller-owned cursor. It only has to be stable between two
    renders, which is what makes the windows cover every loop over a session or
    two.
    """
    pinned, loops = select_core_facts(facts, today)
    pin_text, kept_pins, pins_cut, pin_chars = _render_pinned_tier(
        pinned, cap, always_heading
    )
    # The separator and the loop section's own heading cost characters too, and the
    # frame is spent the moment one loop is shown: charging the separator alone let
    # a 68-character line into a 70-character cap and render 82.
    pin_cost = len(pin_text) + (2 if pin_text else 0)
    frame = len(loops_heading) + 1
    room = 0 if pins_cut > 0 else max(0, cap - pin_cost - frame)
    shown, hidden, lines = _fit_loops(_rotated(loops, offset), room, today)
    blocks = [pin_text] if pin_text else []
    if lines:
        blocks.append(render_section(loops_heading, lines))
    scheduled_shown, scheduled_hidden = append_scheduled_section(
        blocks, facts, cap, today, enabled=include_scheduled
    )
    is_pin_starved = _is_tier_pin_starved(
        bool(pinned), pins_cut, pin_chars, cap, shown, hidden, room
    )
    return CoreView(
        text="\n\n".join(blocks),
        pins=kept_pins,
        pins_cut=pins_cut,
        shown=tuple(shown),
        hidden=tuple(hidden),
        pin_chars=pin_chars,
        cap=cap,
        scheduled_shown=scheduled_shown,
        scheduled_hidden=scheduled_hidden,
        is_pin_starved=is_pin_starved,
    )


def _render_pinned_tier(
    pinned: Sequence[Fact], cap: int, always_heading: str
) -> tuple[str, tuple[Fact, ...], int, int]:
    """Render and bound the pinned tier without emitting an orphaned heading."""
    if not pinned:
        return "", (), 0, 0
    full_pin_text = render_section(
        always_heading, [render_fact_line(fact) for fact in pinned]
    )
    pin_text = (
        cut_lines(full_pin_text, cap) if len(full_pin_text) > cap else full_pin_text
    )
    pin_lines = set(pin_text.splitlines())
    kept_pins = tuple(fact for fact in pinned if render_fact_line(fact) in pin_lines)
    if not kept_pins:
        return "", (), len(pinned), len(full_pin_text)
    return pin_text, kept_pins, len(pinned) - len(kept_pins), len(pin_text)


def _is_tier_pin_starved(
    has_pins: bool,
    pins_cut: int,
    pin_chars: int,
    cap: int,
    shown: Sequence[Fact],
    hidden: Sequence[Fact],
    room: int,
) -> bool:
    if not has_pins:
        return False
    return (
        pins_cut > 0 or pin_chars >= cap or (bool(hidden) and not shown and room == 0)
    )


def block_budget(view: CoreView) -> CoreBudget:
    """What the block spends, for the note beside it.

    Not `core_budget`: that one measures the *store* against the cap, so every
    rotated loop counts as cut by it. Here nothing was cut — the window moved — so
    the figures have to come from the view, or the block would report a cap
    overflow in the same breath as the line that explains the rotation.
    """
    return CoreBudget(
        chars=len(view.text),
        cap=view.cap,
        pinned=len(view.pins),
        loops=len(view.shown),
        cut=view.pins_cut,
    )


def render_window_note(view: CoreView, listed: int = 6) -> str:
    """One line saying what the window left out, or ``""`` when it left nothing.

    The ids are the point. A count alone tells a reader that something is missing
    and nothing about what, and the whole failure this rotation replaces was loops
    disappearing without a trace. When the pinned tier fills the cap, or leaves
    too little room for the loop section's heading, or starves a tier in
    two-tier mode, the line says so first, because that is the figure the reader
    can act on. It names which of those it is: a pin that fits the cap is not
    "alone" over it.
    """
    parts: list[str] = []
    if view.is_pin_starved or (bool(view.pins) and view.pin_chars >= view.cap):
        if view.shown and view.hidden:
            parts.append(
                f"The pinned tier uses {view.pin_chars} of {view.cap} characters "
                "and leaves no room for open loops in a starved tier "
                f"({_format_hidden_ids(view.hidden, listed)}). "
                "Unpin a claim to make room."
            )
        elif view.pin_chars >= view.cap:
            parts.append(
                f"The pinned tier alone costs {view.pin_chars} of {view.cap} "
                "characters, so no open loop fits this block. "
                "Unpin a claim to make room."
            )
        else:
            parts.append(
                f"The pinned tier costs {view.pin_chars} of {view.cap} "
                "characters, which leaves too little room for the open-loops "
                "section (its heading included), so no open loop fits this "
                "block. Unpin a claim to make room."
            )
    elif view.hidden:
        total = len(view.shown) + len(view.hidden)
        parts.append(
            f"Open loops rotate: this block shows {len(view.shown)} of {total}. "
            f"Not in this window: {_format_hidden_ids(view.hidden, listed)} — "
            "they return in a later window, so none is lost."
        )
    if view.scheduled_hidden:
        total_sched = len(view.scheduled_shown) + len(view.scheduled_hidden)
        parts.append(
            f"Active Today shows {len(view.scheduled_shown)} of {total_sched}. "
            f"Omitted by the cap: {_format_hidden_ids(view.scheduled_hidden, listed)}."
        )
    return "\n".join(parts)


def append_scheduled_section(
    blocks: list[str],
    facts: Sequence[Fact],
    cap: int,
    today: str,
    *,
    enabled: bool = True,
) -> tuple[tuple[Fact, ...], tuple[Fact, ...]]:
    """Append ``## Active Today (<day>)`` inside the remaining *cap*, if any match."""
    if not enabled:
        return (), ()
    scheduled = sorted(
        (fact for fact in facts if is_scheduled_for_day(fact, today)),
        key=lambda fact: fact.id,
    )
    if not scheduled:
        return (), ()
    heading = f"{ACTIVE_TODAY_HEADING} ({today})"
    used = len("\n\n".join(blocks))
    sep = 2 if blocks else 0
    room = max(0, cap - used - sep - len(heading) - 1)
    shown, hidden, lines = _fit_loops(scheduled, room, "")
    if lines:
        blocks.append(render_section(heading, lines))
    return tuple(shown), tuple(hidden)


def _rotated(facts: Sequence[Fact], offset: int) -> list[Fact]:
    """*facts* starting at *offset*, wrapping. A short list starts at zero."""
    if not facts:
        return []
    start = offset % len(facts)
    return [*facts[start:], *facts[:start]]


def _fit_loops(
    facts: Sequence[Fact], room: int, today: str
) -> tuple[list[Fact], list[Fact], list[str]]:
    """The loops that fit in *room*, the ones that did not, and the rendered lines.

    A line that does not fit is skipped, not fatal: the window keeps scanning, so a
    single long loop cannot starve the rest of the list. The kept lines stay in the
    order the window walked them, which is what makes the block readable as a list.
    """
    shown: list[Fact] = []
    hidden: list[Fact] = []
    lines: list[str] = []
    used = 0
    for fact in facts:
        line = render_fact_line(fact, today)
        cost = len(line) + (1 if lines else 0)
        if used + cost > room:
            hidden.append(fact)
            continue
        shown.append(fact)
        lines.append(line)
        used += cost
    return shown, hidden, lines


def _format_hidden_ids(facts: Sequence[Fact], listed: int) -> str:
    named = [fact.id for fact in facts[:listed]]
    rest = len(facts) - len(named)
    more = f" and {rest} more" if rest > 0 else ""
    return f"{', '.join(named)}{more}"
