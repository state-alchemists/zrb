"""Tests for LLM configuration mixins under `zrb.config.mixins.llm`."""

from zrb.config.config import Config
from zrb.config.mixins.llm.content import LLMContentMixin
from zrb.config.mixins.llm.history import LLMHistoryMixin
from zrb.config.mixins.llm.memory import LLMMemoryMixin
from zrb.config.mixins.llm.snapshot import LLMSnapshotMixin
from zrb.config.mixins.llm.summarization import LLMSummarizationMixin


def test_llm_content_mixin_composes_focused_mixins():
    assert issubclass(LLMContentMixin, LLMHistoryMixin)
    assert issubclass(LLMContentMixin, LLMMemoryMixin)
    assert issubclass(LLMContentMixin, LLMSnapshotMixin)
    assert issubclass(LLMContentMixin, LLMSummarizationMixin)


def test_config_exposes_settings_from_all_split_llm_content_mixins():
    cfg = Config()
    assert cfg.LLM_HISTORY_DIR
    assert cfg.LLM_MEMORY_DIR.endswith("memory-v1")
    assert cfg.LLM_SNAPSHOT_DIR
    assert cfg.LLM_HISTORY_SUMMARIZATION_WINDOW >= 0
