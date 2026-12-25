"""Masking old tool results when the provider's cache has already lapsed.

A prefix cache lives minutes. A turn that opens after a long quiet gap re-reads
the whole history at full price whatever it holds, so the tool results that are
no longer being worked on are the one thing worth not paying for twice. This
module replaces each of them with a pointer to its verbatim file — the file
`tool_result_pruner.py` writes for an oversized result — and leaves everything
else alone: no model is asked, the text is not paraphrased, and the model can
open the file when it needs the output back.

It is a no-op below the gap, on the most recent `MASK_AGE_MESSAGES` messages,
on a history that ends mid-turn, and on a result that is already a pointer, so
running it twice changes nothing the first run did not.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from zrb.config.config import CFG
from zrb.llm.engine.agent.run.round_budget import MASK_AGE_MESSAGES
from zrb.llm.engine.summarizer.message_processor import is_condensed_result
from zrb.llm.engine.summarizer.tool_result_pruner import (
    render_masked_tool_result,
    spill_tool_result,
)

if TYPE_CHECKING:
    from zrb.llm.contracts.config.limiter import LLMLimiter
    from zrb.llm.contracts.types import ModelMessage

MIN_MASK_TOKENS = 256
"""Smallest result worth masking.

The stand-in costs about sixty tokens (the header, the path, the reason), and a
result near that size is cheaper to keep than to send the model to a file for.
"""


@dataclass(frozen=True)
class ColdMaskOutcome:
    """What one pass did: the history to send and the tokens it dropped."""

    messages: "list[ModelMessage]"
    masked_results: int = 0
    masked_tokens: int = 0


def seconds_since_last_response(
    messages: "list[ModelMessage]", now: datetime | None = None
) -> float | None:
    """Seconds since the newest model response in *messages*, or `None`.

    The response's own timestamp is what the provider's cache clock started
    from, and it is saved with the history, so the gap survives a restart of
    the process: a conversation resumed tomorrow is cold, and says so. A history
    with no response (a first turn) has no cache to have lapsed.
    """
    # lazy: zrb internal (heavy via transitive)
    from zrb.llm.contracts.types import ModelResponse

    for message in reversed(messages):
        stamp = getattr(message, "timestamp", None)
        if isinstance(message, ModelResponse) and isinstance(stamp, datetime):
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
            current = now or datetime.now(timezone.utc)
            return max(0.0, (current - stamp).total_seconds())
    return None


def mask_cold_tool_results(
    messages: "list[ModelMessage]",
    limiter: "LLMLimiter",
    *,
    gap_seconds: float | None,
    session_name: str | None = None,
    history_dir: str | None = None,
    spill: Callable[..., str | None] = spill_tool_result,
) -> ColdMaskOutcome:
    """Replace tool results older than `MASK_AGE_MESSAGES` when the cache is cold.

    *gap_seconds* is the wait before this turn (`seconds_since_last_response`),
    measured by the caller on the history as it arrived: a compaction in
    between writes a fresh summary message, which would make the gap look short.
    Returns *messages* itself, untouched, when nothing applies.
    """
    minutes = CFG.LLM_COLD_CACHE_MASK_MINUTES
    if minutes <= 0 or gap_seconds is None or gap_seconds < minutes * 60:
        return ColdMaskOutcome(messages)
    if _is_mid_turn(messages):
        return ColdMaskOutcome(messages)
    cutoff = len(messages) - MASK_AGE_MESSAGES
    result = list(messages)
    masked_results = masked_tokens = 0
    for index in range(max(0, cutoff)):
        masked, parts, tokens = _mask_message(
            messages[index], limiter, session_name, history_dir, spill
        )
        if parts:
            result[index] = masked
            masked_results += parts
            masked_tokens += tokens
    if not masked_results:
        return ColdMaskOutcome(messages)
    return ColdMaskOutcome(result, masked_results, masked_tokens)


def _is_mid_turn(messages: "list[ModelMessage]") -> bool:
    """Whether the history ends on tool calls still waiting for their results.

    That is a turn resumed after an approval: its messages are the current
    turn's, and the calls it is about to answer must not have their context
    rewritten.
    """
    # lazy: zrb internal (heavy via transitive)
    from zrb.llm.contracts.types import ModelResponse, ToolCallPart

    if not messages or not isinstance(messages[-1], ModelResponse):
        return False
    return any(isinstance(part, ToolCallPart) for part in messages[-1].parts)


def _mask_message(
    message: "ModelMessage",
    limiter: "LLMLimiter",
    session_name: str | None,
    history_dir: str | None,
    spill: Callable[..., str | None],
) -> "tuple[ModelMessage, int, int]":
    """*message* with its large tool results masked, the count and their tokens."""
    # lazy: zrb internal (heavy via transitive)
    from zrb.llm.contracts.types import ModelRequest, ToolReturnPart

    if not isinstance(message, ModelRequest):
        return message, 0, 0
    parts = []
    count = tokens = 0
    for part in message.parts:
        stand_in, freed = (
            _mask_part(part, limiter, session_name, history_dir, spill)
            if isinstance(part, ToolReturnPart)
            else (None, 0)
        )
        if stand_in is None:
            parts.append(part)
            continue
        parts.append(replace(part, content=stand_in))
        count += 1
        tokens += freed
    if not count:
        return message, 0, 0
    return replace(message, parts=parts), count, tokens


def _mask_part(
    part: object,
    limiter: "LLMLimiter",
    session_name: str | None,
    history_dir: str | None,
    spill: Callable[..., str | None],
) -> "tuple[str | None, int]":
    """The stand-in for one tool result and the tokens it frees, or `(None, 0)`.

    A result that cannot be saved is kept: the stand-in is only honest when the
    file it names exists.
    """
    text = _text_of(getattr(part, "content", None))
    if text is None:
        return None, 0
    call_id = str(getattr(part, "tool_call_id", "") or "")
    if is_condensed_result(text, call_id, session_name, history_dir):
        return None, 0
    total = limiter.count_tokens(text)
    if total < MIN_MASK_TOKENS:
        return None, 0
    path = spill(
        text, call_id=call_id, session_name=session_name, history_dir=history_dir
    )
    if not path:
        return None, 0
    stand_in = render_masked_tool_result(total, path)
    return stand_in, max(0, total - limiter.count_tokens(stand_in))


def _text_of(content: object) -> str | None:
    """The text a result is sent as, or `None` for what is not text.

    Strings and JSON-shaped results only: a result holding an image, a binary
    blob or an approval marker has no faithful text to write to a file, and is
    left where it is.
    """
    if isinstance(content, str):
        return content
    if isinstance(content, (dict, list)):
        try:
            return json.dumps(content)
        except (TypeError, ValueError):
            return None
    return None
