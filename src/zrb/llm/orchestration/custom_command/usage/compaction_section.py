"""The `/usage` Compaction section, and why each recent compaction fired."""

from __future__ import annotations

from zrb.llm.contracts.shared.usage_log import (
    COMPACTION_FORCED,
    COMPACTION_IDLE,
    KIND_SUMMARIZATION,
    UsageRecord,
)
from zrb.llm.orchestration.custom_command.usage.aggregate import (
    group_by_model,
    order_by_input_tokens,
)
from zrb.llm.orchestration.custom_command.usage.format import (
    format_duration,
    format_tokens,
)
from zrb.llm.orchestration.custom_command.usage.model_table import render_model_row

# Enough fires to see a pattern, few enough that a day's compactions do not
# bury the table above them.
_FIRE_LINE_LIMIT = 5


def render_compaction_section(records: list[UsageRecord]) -> list[str]:
    """The model table's columns, over the compacting runs only.

    Its own total, not a share of the table's: what the summarizer read is what
    the conversation cost to keep, and a user asking whether compaction is
    expensive wants that number beside the turn total. No header row, since the
    table above already named these columns.
    """
    compactions = [record for record in records if record.kind == KIND_SUMMARIZATION]
    if not compactions:
        return []
    ordered = order_by_input_tokens(group_by_model(compactions))
    wall_time = sum(record.duration_ms for record in compactions)
    return [
        "  Compaction",
        *(f"    {render_model_row(model, runs)}" for model, runs in ordered),
        f"    {len(compactions)} compaction(s) · {format_duration(wall_time)} of wall "
        "time · not counted in the table above",
        *_render_fire_lines(compactions),
    ]


def _render_fire_lines(compactions: list[UsageRecord]) -> list[str]:
    """Why each recent compaction ran: the fact its cost alone cannot show.

    Newest first and capped, since the question worth answering is what the
    trigger is doing now.
    """
    ordered = sorted(compactions, key=lambda record: record.timestamp, reverse=True)
    lines = ["    fires (newest first)"]
    lines.extend(
        f"      {_render_fire_line(record)}" for record in ordered[:_FIRE_LINE_LIMIT]
    )
    earlier = len(ordered) - _FIRE_LINE_LIMIT
    if earlier > 0:
        lines.append(f"      ... and {earlier} earlier")
    return lines


def _render_fire_line(record: UsageRecord) -> str:
    # The year is printed: the log is never rotated, so two same-day fires a
    # year apart would otherwise read as twins.
    when = record.timestamp.astimezone().strftime("%Y-%m-%d %H:%M")
    detail = record.compaction
    if detail is None:
        return f"{when}  reason not recorded"
    if detail.reason == COMPACTION_FORCED:
        return f"{when}  forced · {detail.messages} message(s)"
    if detail.reason == COMPACTION_IDLE:
        return (
            f"{when}  idle · {format_tokens(detail.history_tokens)} past the "
            f"{format_tokens(detail.allowed_tokens)} idle gate · {detail.messages} "
            "message(s)"
        )
    return (
        f"{when}  {detail.reason} · {format_tokens(detail.history_tokens)} of "
        f"{format_tokens(detail.allowed_tokens)} allowed · {detail.messages} of "
        f"{detail.window} message(s) · prompt {format_tokens(detail.prompt_tokens)}"
    )
