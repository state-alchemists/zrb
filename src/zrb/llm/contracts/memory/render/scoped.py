"""The core projected for a scope: a global tier, then the project's own.

A scope with no loops of its own still sees the global tier and `## Active
Today`. When both tiers hold claims each gets its own scoped heading, so the
reader knows which scope a line came from.
"""

from __future__ import annotations

from collections.abc import Sequence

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
    scope = normalize_scope(active_scope)
    global_facts = [
        fact for fact in facts if normalize_scope(fact.scope) == GLOBAL_SCOPE
    ]
    if scope == GLOBAL_SCOPE:
        return render_core_view(global_facts, cap, today, global_offset)
    ancestors = set(scope_ancestors(scope)) - {GLOBAL_SCOPE}
    project_facts = [fact for fact in facts if normalize_scope(fact.scope) in ancestors]
    return _project_two_tiers(
        global_facts,
        project_facts,
        cap,
        today,
        scope,
        global_offset,
        project_offset,
    )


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
    always_h = f"{ALWAYS_HEADING} — {scope}"
    loops_h = f"{LOOPS_HEADING} — {scope}"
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
    # Reserve 2 characters for the `\n\n` separator between the two tiers and
    # pass the actual scoped headings into `render_core_view` so the combined
    # projection can never exceed `cap`.
    usable = max(0, cap - 2)
    half = usable // 2
    g_view = render_core_view(
        global_facts, half, today, global_offset, include_scheduled=False
    )
    p_view = render_core_view(
        project_facts,
        usable - half,
        today,
        project_offset,
        always_heading=always_h,
        loops_heading=loops_h,
        include_scheduled=False,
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
    )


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
    )
