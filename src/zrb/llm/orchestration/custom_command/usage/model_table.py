"""The `/usage` model table and the footer under it."""

from __future__ import annotations

from zrb.llm.contracts.shared.usage_log import UsageRecord
from zrb.llm.orchestration.custom_command.usage.aggregate import (
    CACHE_READ_TOKENS,
    INPUT_TOKENS,
    group_by_model,
    order_by_input_tokens,
    sum_field,
)
from zrb.llm.orchestration.custom_command.usage.format import (
    MODEL_WIDTH,
    UNPRICED,
    ellipsize,
    format_duration,
    format_token_columns,
)


def render_model_table(records: list[UsageRecord]) -> str:
    ordered = order_by_input_tokens(group_by_model(records))
    rows = [
        f"  {'model':<{MODEL_WIDTH}}{'runs':>6}{'input':>10}"
        f"{'output':>10}{'cache read':>12}{'cost':>10}"
    ]
    rows.extend(f"  {render_model_row(model, runs)}" for model, runs in ordered)
    return "\n".join(rows)


def render_model_row(model: str, runs: list[UsageRecord]) -> str:
    """One table row, without its indent: the table owns two spaces, a section four."""
    return (
        f"{ellipsize(model, MODEL_WIDTH):<{MODEL_WIDTH}}"
        f"{format_token_columns(runs)}"
        f"{_format_cost(runs):>10}"
    )


def render_footer(records: list[UsageRecord]) -> list[str]:
    tool_calls = sum(record.tool_calls for record in records)
    # Wall time, not API time: the runner's timer surrounds a whole round, so it
    # includes tool execution and any wait for approval.
    run_ms = sum(record.duration_ms for record in records)
    lines = [
        f"  cache   {_get_cache_ratio(records):.0%} of input tokens came from the prompt cache",
        f"  runs    {len(records)} run(s) · {tool_calls} tool call(s) · "
        f"{format_duration(run_ms)} of wall time",
    ]
    # A window with no tool calls has no batching shape to report.
    if tool_calls:
        lines.append(
            f"  batch   {_get_calls_per_round(records):.1f} tool call(s) per round"
        )
    unpriced = [record for record in records if record.cost is None]
    if unpriced:
        lines.append(
            f"  cost    {len(unpriced)} run(s) unpriced — their cost is unknown, "
            "not zero"
        )
    unmeasured = sum(record.unmeasured_requests for record in records)
    if unmeasured:
        lines.append(
            f"  note    {unmeasured} request(s) reported no usage: the totals "
            "under-report them"
        )
    return lines


def _format_cost(runs: list[UsageRecord]) -> str:
    """The priced total, marked `*` when only some runs in the row were priced."""
    priced = [record.cost for record in runs if record.cost is not None]
    if not priced:
        return UNPRICED
    mark = "*" if len(priced) != len(runs) else ""
    return f"${sum(priced):.2f}{mark}"


def _get_cache_ratio(records: list[UsageRecord]) -> float:
    """Cache reads over input tokens, as pydantic-ai defines the ratio:
    `input_tokens` already includes the cached reads."""
    input_tokens = sum_field(records, INPUT_TOKENS)
    if not input_tokens:
        return 0.0
    return sum_field(records, CACHE_READ_TOKENS) / input_tokens


def _get_calls_per_round(records: list[UsageRecord]) -> float:
    """Tool calls per model request across the window.

    `requests` is the round count, so this measures batching rather than
    activity: every round re-sends the whole conversation. Zero when nothing was
    measured.
    """
    requests = sum(record.requests for record in records)
    if not requests:
        return 0.0
    return sum(record.tool_calls for record in records) / requests
