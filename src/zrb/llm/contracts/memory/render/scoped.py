"""The core projected for a scope: a global tier, then the project's own.

A scope with no loops of its own still sees the global tier and `## Active
Today`. When both tiers hold claims each gets its own scoped heading, so the
reader knows which scope a line came from.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

from zrb.llm.contracts.memory.model import (
    GLOBAL_SCOPE,
    Fact,
    normalize_scope,
    scope_ancestors,
)
from zrb.llm.contracts.memory.render.fact import is_open_loop, is_pinned_fact
from zrb.llm.contracts.memory.render.layout import ALWAYS_HEADING, LOOPS_HEADING
from zrb.llm.contracts.memory.render.window import (
    CoreView,
    append_scheduled_section,
    render_core_view,
)


def render_scoped_core_view(
    facts: Sequence[Fact],
    cap: int,
    today: str = "",
    active_scope: str = GLOBAL_SCOPE,
    global_offset: int = 0,
    project_offset: int = 0,
) -> CoreView:
    """Two-tier dynamic projection for ``(*, active_scope)``."""
    scope, global_facts, project_facts = _partition_scoped_facts(facts, active_scope)
    if scope == GLOBAL_SCOPE:
        return render_core_view(global_facts, cap, today, global_offset)
    return _project_two_tiers(
        global_facts,
        project_facts,
        cap,
        today,
        scope,
        global_offset,
        project_offset,
    )


def measure_scoped_tier_budget(
    fact: Fact,
    facts: Sequence[Fact],
    cap: int,
    active_scope: str = GLOBAL_SCOPE,
    as_of_day: str = "",
    *,
    measure_core: Callable[..., str],
) -> tuple[int, int]:
    """Return ``(measured_chars, tier_limit)`` for *fact*'s tier under *active_scope*.

    Uses the same scope partition, scoped headings and two-tier cap split as
    `render_scoped_core_view`, measured at widest open-loop age so write-time
    refusal and runtime projection cannot drift apart.
    """
    scope, global_facts, project_facts = _partition_scoped_facts(facts, active_scope)
    if scope == GLOBAL_SCOPE:
        return len(measure_core(global_facts, as_of_day=as_of_day)), cap
    always_h, loops_h = _scoped_headings(scope)
    global_text = measure_core(global_facts, as_of_day=as_of_day)
    project_text = measure_core(
        project_facts,
        as_of_day=as_of_day,
        always_heading=always_h,
        loops_heading=loops_h,
    )
    is_global = normalize_scope(fact.scope) == GLOBAL_SCOPE
    if global_text and project_text:
        global_cap, project_cap = _split_two_tier_cap(cap)
        if is_global:
            return len(global_text), global_cap
        return len(project_text), project_cap
    return (len(global_text) if is_global else len(project_text)), cap


def _partition_scoped_facts(
    facts: Sequence[Fact], active_scope: str
) -> tuple[str, list[Fact], list[Fact]]:
    scope = normalize_scope(active_scope)
    global_facts = [
        fact for fact in facts if normalize_scope(fact.scope) == GLOBAL_SCOPE
    ]
    if scope == GLOBAL_SCOPE:
        return scope, global_facts, []
    ancestors = set(scope_ancestors(scope)) - {GLOBAL_SCOPE}
    project_facts = [fact for fact in facts if normalize_scope(fact.scope) in ancestors]
    return scope, global_facts, project_facts


def _scoped_headings(scope: str) -> tuple[str, str]:
    return f"{ALWAYS_HEADING} — {scope}", f"{LOOPS_HEADING} — {scope}"


def _split_two_tier_cap(cap: int) -> tuple[int, int]:
    """Split *cap* across global and project tiers, reserving the ``\\n\\n`` separator."""
    usable = max(0, cap - 2)
    half = usable // 2
    return half, usable - half


def _has_core_entries(facts: Sequence[Fact], today: str = "") -> bool:
    return any(
        is_pinned_fact(fact, today) or is_open_loop(fact, today) for fact in facts
    )


def _project_two_tiers(
    global_facts: Sequence[Fact],
    project_facts: Sequence[Fact],
    cap: int,
    today: str,
    scope: str,
    global_offset: int,
    project_offset: int,
) -> CoreView:
    all_inherited = [*global_facts, *project_facts]
    has_global = _has_core_entries(global_facts, today)
    has_project = _has_core_entries(project_facts, today)
    always_h, loops_h = _scoped_headings(scope)
    if not has_project:
        base = render_core_view(
            global_facts, cap, today, global_offset, include_scheduled=False
        )
        return _with_scheduled_section(base, all_inherited, cap, today)
    if not has_global:
        base = render_core_view(
            project_facts,
            cap,
            today,
            project_offset,
            always_heading=always_h,
            loops_heading=loops_h,
            include_scheduled=False,
        )
        return _with_scheduled_section(base, all_inherited, cap, today)
    g_view, p_view = _render_balanced_tiers(
        global_facts,
        project_facts,
        cap,
        today,
        always_h,
        loops_h,
        global_offset,
        project_offset,
    )
    parts = [text for text in (g_view.text, p_view.text) if text.strip()]
    scheduled_shown, scheduled_hidden = append_scheduled_section(
        parts, all_inherited, cap, today
    )
    return CoreView(
        text="\n\n".join(parts),
        pins=(*g_view.pins, *p_view.pins),
        pins_cut=g_view.pins_cut + p_view.pins_cut,
        shown=(*g_view.shown, *p_view.shown),
        hidden=(*g_view.hidden, *p_view.hidden),
        pin_chars=g_view.pin_chars + p_view.pin_chars,
        cap=cap,
        scheduled_shown=scheduled_shown,
        scheduled_hidden=scheduled_hidden,
        is_pin_starved=g_view.is_pin_starved or p_view.is_pin_starved,
    )


def _has_tier_overflow(view: CoreView) -> bool:
    return view.pins_cut > 0 or bool(view.hidden)


def _render_balanced_tiers(
    global_facts: Sequence[Fact],
    project_facts: Sequence[Fact],
    cap: int,
    today: str,
    always_h: str,
    loops_h: str,
    global_offset: int,
    project_offset: int,
) -> tuple[CoreView, CoreView]:
    # Reserve 2 characters for the `\n\n` separator between the two tiers and
    # pass the actual scoped headings into `render_core_view` so the combined
    # projection can never exceed `cap`. When one tier finishes under its half,
    # lend its unused budget to the other tier if the other tier overflowed.
    global_cap, project_cap = _split_two_tier_cap(cap)
    g_view = render_core_view(
        global_facts, global_cap, today, global_offset, include_scheduled=False
    )
    p_view = render_core_view(
        project_facts,
        project_cap,
        today,
        project_offset,
        always_heading=always_h,
        loops_heading=loops_h,
        include_scheduled=False,
    )
    p_slack = max(0, project_cap - len(p_view.text))
    g_slack = max(0, global_cap - len(g_view.text))
    if _has_tier_overflow(g_view) and not _has_tier_overflow(p_view) and p_slack > 0:
        g_view = render_core_view(
            global_facts,
            global_cap + p_slack,
            today,
            global_offset,
            include_scheduled=False,
        )
    elif _has_tier_overflow(p_view) and not _has_tier_overflow(g_view) and g_slack > 0:
        p_view = render_core_view(
            project_facts,
            project_cap + g_slack,
            today,
            project_offset,
            always_heading=always_h,
            loops_heading=loops_h,
            include_scheduled=False,
        )
    return g_view, p_view


def _with_scheduled_section(
    base: CoreView, all_inherited: Sequence[Fact], cap: int, today: str
) -> CoreView:
    parts = [base.text] if base.text.strip() else []
    scheduled_shown, scheduled_hidden = append_scheduled_section(
        parts, all_inherited, cap, today
    )
    return CoreView(
        text="\n\n".join(parts),
        pins=base.pins,
        pins_cut=base.pins_cut,
        shown=base.shown,
        hidden=base.hidden,
        pin_chars=base.pin_chars,
        cap=base.cap,
        scheduled_shown=scheduled_shown,
        scheduled_hidden=scheduled_hidden,
        is_pin_starved=base.is_pin_starved,
    )
