"""One row per tool, however the call was spelled."""

from types import SimpleNamespace
from typing import cast

from zrb.llm.contracts.shared.usage_log import UsageRecord
from zrb.llm.orchestration.custom_command.usage.tools import render_tools_section


def _record(
    tool_counts: dict[str, int], tool_errors: dict[str, int] | None = None
) -> UsageRecord:
    return cast(
        UsageRecord,
        SimpleNamespace(tool_counts=tool_counts, tool_errors=tool_errors or {}),
    )


def test_a_lane_spelling_of_read_is_counted_with_read():
    lines = render_tools_section(
        [_record({"read_file": 27}), _record({"Read": 3})], ["Read", "Shell"]
    )
    text = "\n".join(lines)
    assert "read_file" not in text
    assert "Read" in text
    assert "30 call(s)" in text
    assert "never called" in text and "Read" not in text.split("never called")[1]


def test_a_replaced_tool_keeps_its_own_row():
    lines = render_tools_section(
        [_record({"BoardRead": 22}), _record({"BoardMap": 5})], ["BoardMap"]
    )
    text = "\n".join(lines)
    assert "BoardRead" in text
    assert "BoardMap" in text


def test_an_errors_row_follows_the_same_spelling():
    lines = render_tools_section(
        [_record({"read_file": 2}, {"read_file": 1})], ["Read"]
    )
    text = "\n".join(lines)
    assert "read_file" not in text
    assert "1 error(s)" in text
