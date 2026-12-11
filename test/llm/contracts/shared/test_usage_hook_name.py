"""A hook's line says which hook spent it, and the lines before it stay readable.

`hook_agent` is every AGENT-type hook at once — the reviewer, the judge, the
recall, the week note — so the component row answers what they cost together
and never which of them spent it. `UsageRecord.hook` answers that, and arrives
after the fact: every line already on disk reads back unnamed.
"""

import json
from datetime import datetime, timezone

import pytest
from pydantic_ai.usage import RunUsage

from zrb.config.config import CFG
from zrb.llm.contracts.shared.usage_log import (
    COMPONENT_HOOK,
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


def test_a_line_names_the_hook_that_spent_it(usage_dir):
    """Without the name, "which hook cost the most" is a shape, not a fact."""
    written = record_usage(
        RunUsage(input_tokens=1200, requests=1),
        model="m",
        component=COMPONENT_HOOK,
        hook="memory-reviewer",
        when=JANUARY,
    )
    assert written is not None

    (record,) = read_records()

    assert record.hook == "memory-reviewer"
    assert record.component == COMPONENT_HOOK


def test_a_line_written_before_the_hook_existed_still_reads(usage_dir):
    """Every hook line already in the log is unnamed, not unreadable.

    A required field would make the parse drop those lines, and with them the
    tokens the user paid for — the whole point of the log.
    """
    written = record_usage(
        RunUsage(input_tokens=1200, requests=1),
        model="m",
        component=COMPONENT_HOOK,
        when=JANUARY,
    )
    assert written is not None
    raw = written.to_dict()
    raw.pop("hook")
    with open(usage_store_path(JANUARY), "w", encoding="utf-8") as stream:
        stream.write(json.dumps(raw) + "\n")

    (record,) = read_records()

    assert record.hook == ""
    assert record.input_tokens == 1200
