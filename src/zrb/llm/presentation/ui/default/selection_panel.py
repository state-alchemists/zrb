"""Frame rendering for the choice widget (`UISelection`).

Pure functions from a `ChoiceSpec` plus the widget's cursor, checked rows and
row cap to painted fragments. Keeping them free of widget state lets the panel
layout be read and tested apart from the key handling.
"""

from __future__ import annotations

import textwrap
from dataclasses import dataclass
from typing import TYPE_CHECKING

from zrb.llm.contracts.util.choice_spec_format import get_option_label
from zrb.llm.presentation.ui.default.app.docking import rendered_row_count

if TYPE_CHECKING:
    from prompt_toolkit.formatted_text import StyleAndTextTuples


FREE_TEXT_LABEL = "✎ Type my own answer…"

# Gutter glyph on a row whose option is the one the model advises.
RECOMMENDED_MARK = "★"

# What a truncated context ends on.
ELLIPSIS = "…"

# Rows the key hint takes at the bottom of the panel: a blank line and the hint
# itself. They stay painted however short the panel gets — the hint carries the
# ★ legend, and an unexplained marker is worse than a scrolled option.
HINT_ROWS = 2


@dataclass(frozen=True)
class _Row:
    """One selectable row: an option, or the synthetic free-text one."""

    index: int
    label: str
    description: str = ""
    recommended: bool = False
    is_free_text: bool = False


def count_choice_rows(spec: dict) -> int:
    """Selectable rows: the options plus the synthetic free-text one."""
    return len(spec.get("options", [])) + 1


def render_choice_panel(
    spec: dict, *, width: int, cursor: int, selected: "set[int]", row_cap: int
) -> "tuple[StyleAndTextTuples, int]":
    """Every row the panel would paint, and the row the cursor sits on."""
    body, row_starts = _create_body(spec, width, cursor, selected)
    context = _create_context(spec, width, body, row_cap)
    cursor_row = rendered_row_count(context) + row_starts[cursor]
    return context + body, cursor_row


def _create_body(
    spec: dict, width: int, cursor: int, selected: "set[int]"
) -> "tuple[StyleAndTextTuples, list[int]]":
    """The question, the rows and the key hint — everything but the context.

    The second value is the painted row each selectable row starts on, so
    the visible slice can be kept on the one the cursor is on.
    """
    multi = bool(spec.get("multi_select"))
    rows = _create_rows(spec)
    frags: StyleAndTextTuples = [
        ("class:choice.question bold", f" {line}\n")
        for line in _wrap(_question_text(spec), width - 1)
    ]
    painted = len(frags)
    row_starts: list[int] = []
    for row in rows:
        frags.append(("class:choice.option", "\n"))
        painted += 1
        row_starts.append(painted)
        row_frags = _render_row(row, multi, width, cursor, selected)
        frags += row_frags
        painted += len(row_frags)
    hint = _hint_text(multi, any(row.recommended for row in rows))
    frags.append(("class:choice.hint", f"\n{hint}\n"))
    return frags, row_starts


def _question_text(spec: dict) -> str:
    index, total = spec.get("index", 1), spec.get("total", 1)
    counter = f"  ({index}/{total})" if total > 1 else ""
    return f"{spec.get('question', '')}{counter}"


def _hint_text(multi: bool, has_recommended: bool) -> str:
    hint = (
        " ↑/↓ move · space toggle · enter confirm · esc cancel"
        if multi
        else " ↑/↓ move · enter confirm · esc cancel"
    )
    if has_recommended:
        hint += f" · {RECOMMENDED_MARK} recommended"
    return hint


def _create_context(
    spec: dict, width: int, body: "StyleAndTextTuples", row_cap: int
) -> "StyleAndTextTuples":
    """The context, above the question, clamped to what the cap leaves over."""
    lines = _wrap(spec.get("context") or "", width - 1)
    if not lines:
        return []
    # The cap holds the whole panel — it is docked into the layout, so
    # its rows come out of the transcript — which makes the context's
    # budget what the question, the rows and the hint leave over, minus the
    # blank line that separates the context from the question. On a screen
    # too short for any of it the options win, and the full context is still
    # recorded in scrollback with the answer.
    budget = row_cap - rendered_row_count(body) - 1
    lines = _clamp_lines(lines, budget, width - 1)
    if not lines:
        return []
    frags: StyleAndTextTuples = [
        ("class:choice.context", f" {line}\n") for line in lines
    ]
    frags.append(("class:choice.context", "\n"))
    return frags


def _create_rows(spec: dict) -> "list[_Row]":
    """Every selectable row: the options, then the synthetic free-text one."""
    rows = [
        _Row(
            index=i,
            label=get_option_label(opt, i),
            description=opt.get("description", ""),
            recommended=bool(opt.get("recommended")),
        )
        for i, opt in enumerate(spec.get("options", []))
    ]
    rows.append(_Row(len(rows), FREE_TEXT_LABEL, is_free_text=True))
    return rows


def _render_row(
    row: _Row, multi: bool, width: int, cursor: int, selected: "set[int]"
) -> "StyleAndTextTuples":
    """One row: its gutter-marked label, then its description beneath it.

    Paragraph-long descriptions would bury an inline label, so they go
    beneath it; continuation lines indent to the label's column so a wrap
    never reads as a new option. The ★ lives in the gutter, so a marked
    option's label stays the plain label an answer resolves to.
    """
    is_cursor = row.index == cursor
    if row.is_free_text:
        marker = "  "
    elif multi:
        marker = "[x] " if row.index in selected else "[ ] "
    else:
        marker = "◉ " if is_cursor else "◯ "
    star = f"{RECOMMENDED_MARK} " if row.recommended else "  "
    style = "class:choice.selected" if is_cursor else "class:choice.option"
    # The highlight covers the description too, as one continuous bar.
    desc_style = style if is_cursor else "class:choice.desc"
    gutter = f" {'❯ ' if is_cursor else '  '}{marker}{star}"
    indent = " " * len(gutter)
    out: StyleAndTextTuples = []
    for line in _wrap(row.label, width - len(gutter)) or [""]:
        out.append((style, _fill(f"{gutter}{line}", width, is_cursor)))
        gutter = indent
    for line in _wrap(row.description, width - len(indent)):
        out.append((desc_style, _fill(f"{indent}{line}", width, is_cursor)))
    return out


def _fill(line: str, width: int, is_cursor: bool) -> str:
    """Pad a highlighted line to full width so the bar has no ragged edge."""
    return (line.ljust(width) if is_cursor else line) + "\n"


def _wrap(text: str, width: int) -> list[str]:
    """Word-wrap `text` to `width`, or `[]` when there is nothing to wrap."""
    if not text:
        return []
    return textwrap.wrap(text, max(10, width)) or [""]


def _clamp_lines(lines: list[str], budget: int, width: int) -> list[str]:
    """At most *budget* of *lines*, the last one ellipsized when some were cut."""
    if budget <= 0:
        return []
    if len(lines) <= budget:
        return lines
    kept = lines[:budget]
    kept[-1] = _ellipsize(kept[-1], width)
    return kept


def _ellipsize(line: str, width: int) -> str:
    """*line* ending in an ellipsis, dropping a word rather than overflow."""
    if len(line) + len(ELLIPSIS) > width:
        line = line.rsplit(" ", 1)[0] if " " in line.strip() else line[:-1]
    return f"{line.rstrip()}{ELLIPSIS}"
