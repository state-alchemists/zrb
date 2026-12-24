"""Cell formatting shared by the `/usage` sections."""

from __future__ import annotations

from zrb.llm.contracts.shared.usage_log import UsageRecord
from zrb.llm.orchestration.custom_command.usage.aggregate import (
    CACHE_READ_TOKENS,
    INPUT_TOKENS,
    OUTPUT_TOKENS,
    sum_field,
)

UNPRICED = "—"
MODEL_WIDTH = 32
# Wide enough for the longest hook name printed under a component
# (`memory-interrupt-log`), so two hooks are read by their whole names.
COMPONENT_WIDTH = 22


def format_tokens(count: int) -> str:
    if count >= 1_000_000:
        return f"{count / 1_000_000:.1f}M"
    if count >= 1_000:
        return f"{count / 1_000:.1f}k"
    return str(count)


def format_duration(milliseconds: int) -> str:
    seconds = milliseconds // 1000
    if seconds < 60:
        return f"{seconds}s"
    minutes, seconds = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes}m {seconds}s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes}m"


def format_idle(seconds: float) -> str:
    """A gap between turns, coarser than `format_duration`.

    A silence is read at a glance, so its seconds add noise rather than
    precision; a run's wall time is the opposite.
    """
    whole = max(0, int(seconds))
    if whole < 60:
        return f"{whole}s"
    minutes = whole // 60
    if minutes < 60:
        return f"{minutes}m"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes}m" if minutes else f"{hours}h"


def format_share(part: int, whole: int) -> str:
    return f"{part / whole:.0%}" if whole else UNPRICED


def ellipsize(text: str, width: int) -> str:
    """*text* cut to *width*, with an ellipsis where the column ends."""
    if len(text) <= width:
        return text
    return text[: width - 1] + "…"


def format_token_columns(runs: list[UsageRecord]) -> str:
    """The run count and the input, output and cache-read totals, as columns."""
    return (
        f"{len(runs):>6}"
        f"{format_tokens(sum_field(runs, INPUT_TOKENS)):>10}"
        f"{format_tokens(sum_field(runs, OUTPUT_TOKENS)):>10}"
        f"{format_tokens(sum_field(runs, CACHE_READ_TOKENS)):>12}"
    )
