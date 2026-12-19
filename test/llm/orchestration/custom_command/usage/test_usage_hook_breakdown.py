"""The hooks under a component: when the split is drawn, and that it sums.

A breakdown that does not sum is worse than no breakdown: the reader adds four
numbers, does not get the fifth, and cannot tell whether the tool is wrong or a
hook was counted somewhere else. And a breakdown that is not drawn when the
window holds nothing but hooks is absent exactly when it is asked for — a
session whose first records are two hooks and no turn yet.

The rows are a partition of the component's records, so they sum by
construction; these tests are what stop a later change from moving the total
onto a different field, or the old "two components" gate from coming back.
"""

import pytest
from pydantic_ai.usage import RunUsage

from zrb.config.config import CFG
from zrb.llm.contracts.shared.usage_log import (
    COMPONENT_HOOK,
    COMPONENT_MAIN,
    read_records,
    record_usage,
)
from zrb.llm.orchestration.custom_command.usage.command import render_usage

# Every count is a multiple of a hundred, so each `k` column prints exactly and
# the sum of the printed rows is the printed sum — no rounding to argue about.
MAIN_RUNS = [
    (6_020_000, 80_400, 5_400_000),
    (80_000, 8_000, 60_000),
]
HOOK_RUNS = [
    ("memory-reviewer", 182_400, 6_100, 160_000),
    ("finish-nudge", 121_900, 4_900, 100_000),
    ("memory-interrupt-log", 71_300, 1_800, 50_000),
    ("", 38_500, 800, 20_000),  # a hook line written before the field existed
]
HOOK_INPUT = 414_100
HOOK_OUTPUT = 13_600
HOOK_CACHE_READ = 330_000


@pytest.fixture
def usage_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(CFG, "LLM_USAGE_DIR", str(tmp_path), raising=False)
    return tmp_path


def _write_rounds(component: str, runs: list, **kwargs) -> None:
    for input_tokens, output_tokens, cache_read_tokens in runs:
        written = record_usage(
            RunUsage(
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cache_read_tokens=cache_read_tokens,
            ),
            model="m",
            component=component,
            **kwargs,
        )
        assert written is not None


def _read_tokens(text: str) -> int:
    """Read a column back: `182.4k` is 182,400, `800` is 800."""
    if text.endswith("M"):
        return round(float(text[:-1]) * 1_000_000)
    if text.endswith("k"):
        return round(float(text[:-1]) * 1_000)
    return int(text)


def _hook_rows(rendered: str) -> tuple[list[str], list[list[str]]]:
    """The `hook_agent` row and the rows printed under it."""
    lines = rendered.splitlines()
    component = next(
        line
        for line in lines
        if line.startswith("    ") and "hook_agent" in line  # heading owns two
    )
    start = lines.index(component) + 1
    sub_rows = []
    for line in lines[start:]:
        if not line.startswith("      "):  # six spaces: one step in, under it
            break
        sub_rows.append(line)
    return component.split(), [row.split() for row in sub_rows]


def test_the_hooks_under_a_component_sum_to_it(usage_dir):
    """Four hooks, named and unnamed, and the component row they sit under."""
    _write_rounds(COMPONENT_MAIN, MAIN_RUNS)
    for hook, input_tokens, output_tokens, cache_read_tokens in HOOK_RUNS:
        _write_rounds(
            COMPONENT_HOOK,
            [(input_tokens, output_tokens, cache_read_tokens)],
            hook=hook,
        )

    rendered = render_usage(list(read_records()), "label", registered_tools=[])
    component, sub_rows = _hook_rows(rendered)

    assert len(sub_rows) == len(HOOK_RUNS), rendered
    # columns: name, runs, input, output, cache read, share
    for column, expected in (
        (2, HOOK_INPUT),
        (3, HOOK_OUTPUT),
        (4, HOOK_CACHE_READ),
    ):
        assert _read_tokens(component[column]) == expected, rendered
        assert sum(_read_tokens(row[column]) for row in sub_rows) == expected, rendered


def test_a_window_holding_only_hooks_still_says_which_one(usage_dir):
    """The hooks ran and no turn was recorded yet — the case the split is for.

    The section used to need a second component, so a session whose first
    records were two hooks drew no attribution at all: the reader asking which
    hook spent the tokens got a section that was not there.
    """
    _write_rounds(COMPONENT_HOOK, [(182_400, 6_100, 160_000)], hook="memory-reviewer")
    _write_rounds(COMPONENT_HOOK, [(121_900, 4_900, 100_000)], hook="finish-nudge")

    rendered = render_usage(list(read_records()), "label", registered_tools=[])

    assert "Who spent it" in rendered
    assert "memory-reviewer" in rendered
    assert "finish-nudge" in rendered


def test_a_window_holding_one_named_hook_says_which_one(usage_dir):
    """One hook and nothing else: the name is still the question being asked.

    The component row pools one hook here, so it answers what the hooks cost
    together without saying which hook it was — and that is the row a reader
    came for. Unnamed, there is no name to draw and no row is added.
    """
    _write_rounds(COMPONENT_HOOK, [(182_400, 6_100, 160_000)], hook="memory-reviewer")

    rendered = render_usage(list(read_records()), "label", registered_tools=[])

    assert "Who spent it" in rendered
    assert "memory-reviewer" in rendered
