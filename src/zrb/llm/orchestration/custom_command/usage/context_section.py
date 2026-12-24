"""The `/usage` "Where the input went" section."""

from __future__ import annotations

from zrb.llm.contracts.shared.usage_log import UsageRecord
from zrb.llm.orchestration.custom_command.usage.format import (
    COMPONENT_WIDTH,
    format_share,
    format_tokens,
)


def render_context_section(records: list[UsageRecord]) -> list[str]:
    """Where the turns' opening requests spent their input, by the local counter.

    Only the first round of a turn carries a composition, so this covers the
    turns whose opening request was measured, and says how many that is. The
    provider's own input for those requests sits beside the estimate, because a
    counter that drifts from what was billed is worth seeing.

    Tool definitions are not in it: they are constant per configuration and
    priced separately (ADR-0055), so folding them in would make a fixed cost
    look like a moving one.
    """
    parts = [
        part for part in (record.context for record in records) if part is not None
    ]
    if not parts:
        return []
    prompt = sum(part.prompt_tokens for part in parts)
    history = sum(part.history_tokens for part in parts)
    message = sum(part.message_tokens for part in parts)
    estimated = prompt + history + message
    reported = sum(
        record.input_tokens for record in records if record.context is not None
    )
    return [
        "  Where the input went",
        _render_row("system prompt", prompt, estimated),
        _render_row("history", history, estimated),
        _render_row("your message", message, estimated),
        f"    {len(parts)} turn(s) · provider reported {format_tokens(reported)} for them",
    ]


def _render_row(label: str, tokens: int, total: int) -> str:
    share = format_share(tokens, total)
    return f"    {label:<{COMPONENT_WIDTH}}{format_tokens(tokens):>10}{share:>7}"
