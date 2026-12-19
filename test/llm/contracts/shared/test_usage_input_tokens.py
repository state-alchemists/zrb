"""`input_tokens` is the whole prompt, cache included, whatever a provider sent.

The log's own definition is `cache_read_tokens / input_tokens`
(`UsageRecord.cache_hit_ratio`), and every share taken from a line depends on
it. One adapter reports the uncached remainder instead, so a line reads
`input 4, cache write 68,704` and the prompt it describes would be negative.
`UsageRecord` counts the cache columns back in whenever a line arrives below
them — from a provider, and from a file written before that ran.
"""

import json
from datetime import datetime, timezone

import pytest
from pydantic_ai.usage import RunUsage

from zrb.config.config import CFG
from zrb.llm.contracts.shared.usage_log import (
    read_records,
    record_usage,
    usage_store_path,
)

JANUARY = datetime(2026, 1, 15, 9, 30, tzinfo=timezone.utc)


@pytest.fixture
def usage_dir(tmp_path, monkeypatch):
    """Point the log at a temporary directory rather than the user's home."""
    monkeypatch.setattr(CFG, "LLM_USAGE_DIR", str(tmp_path), raising=False)
    return tmp_path


def test_a_provider_that_leaves_the_cache_out_of_input_is_counted_back_in(usage_dir):
    """The row keeps the prompt even when the provider sent only its tail."""
    usage = RunUsage(
        input_tokens=4,
        output_tokens=5560,
        cache_read_tokens=20_357,
        cache_write_tokens=68_704,
        requests=2,
    )

    record = record_usage(usage, model="cli-claude", when=JANUARY)

    assert record is not None
    assert record.input_tokens == 89_065
    assert record.cache_hit_ratio < 1


def test_a_line_already_written_that_way_reads_back_whole(usage_dir):
    """A line on disk predates the repair, and is read through it."""
    written = record_usage(
        RunUsage(input_tokens=30_103, output_tokens=414, requests=1),
        model="cli-claude",
        when=JANUARY,
    )
    assert written is not None
    raw = written.to_dict()
    raw.update(input_tokens=2, cache_read_tokens=20_247, cache_write_tokens=9_854)
    with open(usage_store_path(JANUARY), "w", encoding="utf-8") as stream:
        stream.write(json.dumps(raw) + "\n")

    (record,) = read_records()

    assert record.input_tokens == 30_103
    assert record.cache_hit_ratio < 1
