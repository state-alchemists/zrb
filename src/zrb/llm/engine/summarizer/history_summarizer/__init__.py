"""Two-tier history compaction: prune fat results, then summarize the older turns.

The package is split by job: `summary_processor` decides when a compaction
fires, `summary_flow` runs it, `compaction_split` divides the history,
`summary_fitting` keeps the snapshot inside its cap, and `history_assembly`
rebuilds the history the next turn reads.
This module re-exports the names callers import from
`zrb.llm.engine.summarizer.history_summarizer`.
"""

from zrb.llm.engine.summarizer.history_summarizer.summary_fitting import (
    summary_cap,
    summary_timestamp,
)
from zrb.llm.engine.summarizer.history_summarizer.summary_flow import (
    summarize_history,
    summarize_messages,
    warn_forced_compaction,
)
from zrb.llm.engine.summarizer.history_summarizer.summary_processor import (
    compact_idle_history,
    create_summarizer_history_processor,
)

__all__ = [
    "compact_idle_history",
    "create_summarizer_history_processor",
    "summarize_messages",
    "summarize_history",
    "warn_forced_compaction",
    "summary_cap",
    "summary_timestamp",
]
