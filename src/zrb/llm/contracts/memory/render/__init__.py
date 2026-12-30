"""The views of the store, as text.

Pure functions: facts and entries in, text out. No `CFG`, no I/O, so the caller
owns the budget and the tools can measure a document before anything is written —
which is what makes the core's cap a refusal rather than a truncation.

The parts, in the order a block is built: `layout` (fixed text and headings),
`text` (line shaping), `fact` (which claims a view carries and their one line),
`core` (the core and its budget), `window` (the capped core), `scoped` (the
two-tier projection), `recent`, `compose` (the block itself), and `keys` (the
delta's identity strings).

The ordering rules exist so two renders of the same store are the same bytes:

* pinned facts are alphabetical by id — a stable block is a cacheable block, and
  revising one subject does not reorder the rest;
* open loops are newest first, because recency is what makes a thread feel open;
* nothing else changes position when an unrelated file is written.
"""

from zrb.llm.contracts.memory.render.compose import (
    compose_memory,
    render_core_note,
    render_store_note,
)
from zrb.llm.contracts.memory.render.core import (
    CoreBudget,
    core_budget,
    render_core,
    render_widest_core,
)
from zrb.llm.contracts.memory.render.fact import core_line, is_core_fact
from zrb.llm.contracts.memory.render.keys import claim_key, diary_key, id_of
from zrb.llm.contracts.memory.render.layout import (
    ACTIVE_TODAY_HEADING,
    ALWAYS_HEADING,
    DELTA_CLOSE,
    DELTA_OPEN,
    LOOPS_HEADING,
    MEMORY_CLOSE,
    MEMORY_CONTRACT,
    MEMORY_CONTRACT_V1,
    MEMORY_OPEN,
    RECENT_HEADING,
    STORE_WITHHELD,
)
from zrb.llm.contracts.memory.render.recent import (
    render_recent,
    week_note_line,
    year_note_line,
)
from zrb.llm.contracts.memory.render.scoped import (
    measure_scoped_tier_budget,
    render_scoped_core_view,
)
from zrb.llm.contracts.memory.render.text import (
    cut_lines,
    is_injectable_memory_text,
    normalize_one_line,
)
from zrb.llm.contracts.memory.render.window import (
    CoreView,
    block_budget,
    render_core_view,
    render_window_note,
)

__all__ = [
    "ACTIVE_TODAY_HEADING",
    "ALWAYS_HEADING",
    "CoreBudget",
    "CoreView",
    "DELTA_CLOSE",
    "DELTA_OPEN",
    "LOOPS_HEADING",
    "MEMORY_CLOSE",
    "MEMORY_CONTRACT",
    "MEMORY_CONTRACT_V1",
    "MEMORY_OPEN",
    "RECENT_HEADING",
    "STORE_WITHHELD",
    "block_budget",
    "claim_key",
    "compose_memory",
    "core_budget",
    "core_line",
    "cut_lines",
    "diary_key",
    "id_of",
    "is_core_fact",
    "is_injectable_memory_text",
    "measure_scoped_tier_budget",
    "normalize_one_line",
    "render_core",
    "render_core_note",
    "render_core_view",
    "render_recent",
    "render_scoped_core_view",
    "render_store_note",
    "render_widest_core",
    "render_window_note",
    "week_note_line",
    "year_note_line",
]
