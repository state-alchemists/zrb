"""Every tool round says which caller made it: the main agent, a hook, or a lane.

`component` says what kind of work a line accounts for, and `hook_agent` is every
AGENT-type hook at once — the reviewer, the judge, the week note — while
`subagent` is every lane at once. `UsageRecord.hook` and `UsageRecord.agent` name
the one within that kind, and a round that runs inside the block inherits the
name from the ambient caller rather than being told: a hook's tool rounds are
written by the turn runner, which is never handed the hook's name.
"""

import json
from datetime import datetime, timezone

import pytest
from pydantic_ai.usage import RunUsage

from zrb.config.config import CFG
from zrb.llm.contracts.shared.usage_log import (
    COMPONENT_HOOK,
    COMPONENT_MAIN,
    COMPONENT_SUBAGENT,
    read_records,
    record_usage,
    usage_caller,
    usage_component,
    usage_store_path,
)

NOVEMBER = datetime(2026, 11, 3, 8, 0, tzinfo=timezone.utc)


@pytest.fixture
def usage_dir(tmp_path, monkeypatch):
    """Point the log at a temporary directory rather than the user's home."""
    monkeypatch.setattr(CFG, "LLM_USAGE_DIR", str(tmp_path), raising=False)
    return tmp_path


def _write(**kwargs):
    written = record_usage(
        RunUsage(input_tokens=100, requests=1), model="m", when=NOVEMBER, **kwargs
    )
    assert written is not None
    return written


def test_a_round_inside_a_hook_names_that_hook(usage_dir):
    """The hook's tool rounds, not only its opening call, say which hook ran."""
    with usage_component(COMPONENT_HOOK), usage_caller("memory-reviewer"):
        _write(tool_counts={"Read": 2})

    (record,) = read_records()

    assert record.component == COMPONENT_HOOK
    assert record.hook == "memory-reviewer"
    assert record.agent == ""


def test_a_round_inside_a_lane_names_that_lane(usage_dir):
    """A delegation is one of several lanes, and the log says which one."""
    with usage_component(COMPONENT_SUBAGENT), usage_caller("researcher"):
        _write(tool_counts={"Grep": 4})

    (record,) = read_records()

    assert record.component == COMPONENT_SUBAGENT
    assert record.agent == "researcher"
    assert record.hook == ""


def test_the_conversations_own_round_names_neither(usage_dir):
    """Nothing narrower than `main_agent` is running: both fields stay empty."""
    _write(tool_counts={"Read": 1})

    (record,) = read_records()

    assert record.component == COMPONENT_MAIN
    assert record.hook == ""
    assert record.agent == ""


def test_the_caller_does_not_outlive_its_block(usage_dir):
    """A later round does not inherit the lane that ran before it."""
    with usage_component(COMPONENT_SUBAGENT), usage_caller("researcher"):
        _write()
    _write()

    inside, outside = read_records()

    assert inside.agent == "researcher"
    assert outside.agent == ""


def test_a_writers_own_name_wins_over_the_ambient_one(usage_dir):
    """The opening call is named by its writer; the block only fills in."""
    with usage_component(COMPONENT_HOOK), usage_caller("memory-reviewer"):
        _write(hook="memory-week")

    (record,) = read_records()

    assert record.hook == "memory-week"


def test_a_line_written_before_the_field_existed_still_reads(usage_dir):
    """An older lane line is unnamed, not unreadable — the tokens still count."""
    written = _write(component=COMPONENT_SUBAGENT)
    raw = written.to_dict()
    raw.pop("agent")
    with open(usage_store_path(NOVEMBER), "w", encoding="utf-8") as stream:
        stream.write(json.dumps(raw) + "\n")

    (record,) = read_records()

    assert record.agent == ""
    assert record.input_tokens == 100
