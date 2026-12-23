"""The history_summarizer package re-exports the names every caller imports."""

import zrb.llm.engine.summarizer.history_summarizer as history_summarizer
from zrb.llm.engine.summarizer.history_summarizer.summary_fitting import summary_cap
from zrb.llm.engine.summarizer.history_summarizer.summary_flow import summarize_history
from zrb.llm.engine.summarizer.history_summarizer.summary_processor import (
    compact_idle_history,
    create_summarizer_history_processor,
)


def test_the_package_reexports_the_processor_and_the_flow():
    assert (
        history_summarizer.create_summarizer_history_processor
        is create_summarizer_history_processor
    )
    assert history_summarizer.summarize_history is summarize_history
    assert history_summarizer.compact_idle_history is compact_idle_history


def test_the_package_reexports_the_fitting_helpers():
    assert history_summarizer.summary_cap is summary_cap


def test_the_package_names_every_public_member_it_reexports():
    assert set(history_summarizer.__all__) == {
        "compact_idle_history",
        "create_summarizer_history_processor",
        "summarize_messages",
        "summarize_history",
        "warn_forced_compaction",
        "summary_cap",
        "summary_timestamp",
    }
