"""The injected block: its contract, the map, the core, then `## Recent`.

The map is where the block's own pointers resolve and what the core spends to be
here, so it sits in one paragraph directly under the contract.
"""

from __future__ import annotations

from zrb.llm.contracts.memory.model import injection_reason
from zrb.llm.contracts.memory.render.core import CoreBudget
from zrb.llm.contracts.memory.render.layout import (
    MEMORY_CLOSE,
    MEMORY_CONTRACT,
    MEMORY_CONTRACT_V1,
    MEMORY_OPEN,
    STORE_WITHHELD,
)
from zrb.llm.contracts.memory.render.text import format_count, normalize_one_line


def render_store_note(root: str, *, v1_layout: bool = False) -> str:
    """The line that says where the store is, and the path itself under it.

    The block's own lines name their file as `facts/<id>.md`, and a search result
    carries the same relative path — `facts/`, `journal/` (or `diary/` on v1) or
    `log/` — so without the root every pointer a model holds is one it cannot
    open: the contract says "read that file" and the model is left guessing a
    directory.

    The path is written verbatim rather than quoted or escaped, because escaping
    is a language the reader has to decode: JSON doubles every backslash, so a
    Windows root would arrive as something no tool would open. What a path may
    not do is add a line, so its line breaks are folded to spaces — a path that
    holds one is not a path any tool here would open either.

    The root is configuration rather than a claim, and it is read by the same
    model, so it is held to the same rule the claims are: a path carrying an
    instruction marker is withheld, not written at all.

    The check runs on the line as it is written, not on the raw value. A newline
    inside the phrase hides it from a scan of the raw text, and the collapse that
    keeps the path on one line puts the phrase back together — so checking before
    collapsing checks the wrong string.
    """
    path = normalize_one_line(root)
    if injection_reason(path) is not None:
        return STORE_WITHHELD
    journal_label = "`diary/`" if v1_layout else "`journal/`"
    return (
        f"The store root — what a `facts/`, {journal_label} or `log/` path is "
        f"relative to — is the next line, verbatim:\n{path}"
    )


def render_core_note(budget: CoreBudget) -> str:
    """One line: how full the core was, and whether the cap was already cutting.

    A claim the cap dropped leaves no trace in the block — it is absent —
    so a session planning a pin cannot tell whether the room exists. The refusal
    at write time is the backstop; this is the same fact, before the write.

    The figures are the core as it stood when the block was rendered, and the
    line says so. The block rides the conversation's first turn and is never
    rewritten — rewriting a message already in the transcript would invalidate
    every cached token after it — so a claim pinned or forgotten since arrives in
    the `<memory-delta>` instead. Unsigned, the number reads as a live
    measurement, and a stale one is worse than no number at all: it is a figure
    the reader can quote back with confidence and be wrong.
    """
    ratio = budget.chars / budget.cap if budget.cap > 0 else 0.0
    if budget.cut == 0:
        cut = "nothing cut"
    else:
        cut = f"{format_count(budget.cut, 'claim')} cut by the cap"
    return (
        f"Core as of this block: {budget.chars} of {budget.cap} characters ({ratio:.0%}), "
        f"{format_count(budget.pinned, 'pinned claim')} and "
        f"{format_count(budget.loops, 'open loop')}, {cut}."
    )


def compose_memory(
    core: str,
    recent: str,
    store_root: str = "",
    budget: CoreBudget | None = None,
    window_note: str = "",
    *,
    v1_layout: bool = False,
) -> str:
    """The injected block: the contract, its map, the core, then `## Recent`.

    *store_root* and *budget* are where the block's own pointers resolve, and
    what the core is spending to be here. Both are optional so a caller that
    holds neither still renders a block the model can read.

    The budget appears only when the core holds a claim: a store whose first
    turn is `## Recent` alone has nothing to be full of, and a `0 of 4,000` line
    would be noise in the one place the model is told what matters.
    """
    parts = [MEMORY_CONTRACT_V1 if v1_layout else MEMORY_CONTRACT]
    # The address and the budget are one thought — where the store is, and what
    # the core costs to be here — so they sit in one paragraph, not two.
    map_lines: list[str] = []
    if store_root:
        map_lines.append(render_store_note(store_root, v1_layout=v1_layout))
    if budget is not None and (budget.pinned or budget.loops):
        map_lines.append(render_core_note(budget))
    if window_note:
        map_lines.append(window_note)
    if map_lines:
        parts.append("\n".join(map_lines))
    if core.strip():
        parts.append(core.strip())
    if recent.strip():
        parts.append(recent.strip())
    return f"{MEMORY_OPEN}\n" + "\n\n".join(parts) + f"\n{MEMORY_CLOSE}"
