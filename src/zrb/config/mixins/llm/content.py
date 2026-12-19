"""Composed LLM content config: history, memory, snapshots, and summarization."""

from __future__ import annotations

from zrb.config.mixins.llm.history import LLMHistoryMixin
from zrb.config.mixins.llm.memory import LLMMemoryMixin
from zrb.config.mixins.llm.snapshot import LLMSnapshotMixin
from zrb.config.mixins.llm.summarization import LLMSummarizationMixin


class LLMContentMixin(
    LLMHistoryMixin,
    LLMMemoryMixin,
    LLMSnapshotMixin,
    LLMSummarizationMixin,
):
    """Composed LLM content config mixin."""
