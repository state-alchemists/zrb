"""Asking the summarizer model for a summary, with retries and chunking.

`summarize_text_plain` sends text that fits the threshold in one call and splits
the rest, folding the parts back together; each call's numbers are folded into
the compaction's total and the request log. Building the agent is
`engine/agent/summarizer.py`'s.
"""

import asyncio
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from zrb.config.config import CFG
from zrb.context.any_context import zrb_print
from zrb.llm.contracts.config.limiter import LLMLimiter
from zrb.llm.contracts.shared.message_text import (
    TAIL_TOOL_OUTPUT_LIMIT,
    message_to_text,
)
from zrb.llm.contracts.shared.request_log import (
    REASON_SUMMARIZER,
    record_standalone_requests,
)
from zrb.llm.contracts.shared.usage_log import COMPONENT_SUMMARIZER, UsageTotals
from zrb.llm.engine.agent.run.error_classifier import (
    get_retry_wait,
    is_retryable_error,
)
from zrb.llm.engine.agent.summarizer import (
    create_forked_summarizer_agent,
    forked_summary_task,
)
from zrb.util.cli.style import stylize_error, stylize_warning

if TYPE_CHECKING:
    from pydantic_ai import Agent
    from pydantic_ai.models import Model

    from zrb.llm.contracts.shared.request_snapshot import RequestSnapshot
    from zrb.llm.engine.agent.types import ModelMessage


async def summarize_text_plain(
    text: str,
    agent: Any,
    limiter: "LLMLimiter",
    threshold: int,
    spent: "UsageTotals | None" = None,
) -> str:
    """Summarizes a long text into a plain summary, handling chunks if necessary."""
    if not isinstance(text, str):
        try:
            return str(text)
        except Exception:
            return "[Unconvertible content]"
    if threshold <= 0:
        return "[Threshold too low for summarization]"
    text_tokens = limiter.count_tokens(text)
    if text_tokens <= threshold:
        return await summarize_short_text(text, agent, limiter, threshold, spent)
    return await summarize_long_text(text, agent, limiter, threshold, spent=spent)


async def summarize_by_fork(
    snapshot: "RequestSnapshot",
    model: "str | Model",
    spent: "UsageTotals | None" = None,
) -> str:
    """One summary of the whole conversation, written by continuing its last request.

    No chunks: the conversation is the request the model was last sent, so it
    already fits the model's window, and the provider reads it from its cache.
    """
    agent = create_forked_summarizer_agent(snapshot, model)
    result = await _run_agent_with_retry(agent, forked_summary_task(), spent)
    return _as_text(getattr(result, "output", ""))


#: Share of the budget one message may fill. A message past it is clipped, so
#: that every call holds at least a few of them beside the carried snapshot.
_MESSAGE_BUDGET_RATIO = 0.25
#: Share of the budget the snapshot carried into the next call may fill. The
#: summarizer's own cap keeps a snapshot far under it; this holds when it does
#: not, so a call is never larger than the budget.
_CARRIED_BUDGET_RATIO = 0.5
_READING_PREFIX = "Conversation history to summarize:\n\n"
_CLIP_MARKER = "[... {tokens} tokens clipped ...]"


async def summarize_by_reading(
    messages: "Sequence[ModelMessage]",
    agent: "Agent[None, str]",
    limiter: "LLMLimiter",
    budget: int,
    spent: "UsageTotals | None" = None,
) -> str:
    """A summary of *messages* quoted as text, when no request can be forked.

    The conversation is sent as new text under the summarizer's own system prompt,
    so the provider reads none of it from a cache: this costs a full pass, which is
    why the fork is tried first. Each tool result is clipped, and so is any other
    message past a quarter of *budget*, so no single message can overrun a request.

    A history that fits *budget* goes out in one call. A longer one is summarized
    in order: the first messages that fit become a snapshot, which leads the next
    call, and so on, so each request fits the window and nothing is dropped,
    however many calls the history takes. A call holds the snapshot actually
    carried (cut to half of *budget* when it runs longer) and as many messages as
    fit beside it, so *budget* bounds every request, not just the first.
    """
    pieces = _clipped_pieces(messages, limiter, budget)
    prefix_tokens = limiter.count_tokens(_READING_PREFIX)
    costs = [limiter.count_tokens(piece) for piece in pieces]
    if sum(costs) + prefix_tokens > budget:
        zrb_print(
            stylize_warning(
                "  The history is longer than one summary call takes; "
                "summarizing it in parts."
            ),
            plain=True,
        )
    snapshot = ""
    index = 0
    separator_tokens = max(1, limiter.count_tokens("\n"))
    while index < len(pieces):
        carried = _carried_snapshot(snapshot, limiter, budget)
        room = budget - prefix_tokens - limiter.count_tokens(carried)
        start = index
        used = 0
        # At least one message goes in, so every round makes progress; the
        # per-message cap keeps that one inside the budget. Each message after
        # the first also pays for the newline that joins it.
        while index < len(pieces) and (
            index == start or used + separator_tokens + costs[index] <= room
        ):
            used += costs[index] + (separator_tokens if index > start else 0)
            index += 1
        text = _join_request(carried, pieces[start:index])
        # The sums above are estimates: a tokenizer may count a joined text
        # differently from its parts. The request as it will be sent decides.
        while index - start > 1 and limiter.count_tokens(text) > budget:
            index -= 1
            text = _join_request(carried, pieces[start:index])
        result = await _run_agent_with_retry(agent, text, spent)
        snapshot = _as_text(getattr(result, "output", ""))
    return snapshot


def _join_request(carried: str, chunk: "Sequence[str]") -> str:
    """The text one call sends: the prefix, the carried snapshot, the messages."""
    return _READING_PREFIX + "\n".join([carried, *chunk] if carried else chunk)


def _carried_snapshot(snapshot: str, limiter: "LLMLimiter", budget: int) -> str:
    """*snapshot* as it leads the next call: whole, or cut to its share of *budget*.

    A snapshot opens with where things stand and what comes next, so the cut
    keeps those and loses the sections that close it.
    """
    cap = max(1, int(budget * _CARRIED_BUDGET_RATIO))
    if limiter.count_tokens(snapshot) <= cap:
        return snapshot
    return limiter.truncate_text(snapshot, cap)


def _clipped_pieces(
    messages: "Sequence[ModelMessage]", limiter: "LLMLimiter", budget: int
) -> list[str]:
    """Each of *messages* as text, a tool result clipped and a long message cut
    to its share of *budget*."""
    message_cap = max(1, int(budget * _MESSAGE_BUDGET_RATIO))
    return [
        _clip_middle(
            message_to_text(message, TAIL_TOOL_OUTPUT_LIMIT), limiter, message_cap
        )
        for message in messages
    ]


def _clip_middle(text: str, limiter: "LLMLimiter", cap: int) -> str:
    """*text* with its middle replaced by a marker when it is over *cap* tokens.

    The start says what was asked and the end says where it stopped, so both are
    kept. Tokens are mapped to characters by this text's own ratio, with a margin,
    because the limiter can only truncate from the front.
    """
    tokens = limiter.count_tokens(text)
    if tokens <= cap:
        return text
    marker = _CLIP_MARKER.format(tokens=tokens - cap)
    keep = max(0, int(len(text) * cap / tokens * 0.9) - len(marker))
    return f"{text[: keep // 2]}\n{marker}\n{text[len(text) - keep // 2 :]}"


async def summarize_short_text(
    text: str,
    agent: Any,
    limiter: LLMLimiter,
    threshold: int,
    spent: "UsageTotals | None" = None,
) -> str:
    try:
        result = await _run_agent_with_retry(agent, text, spent)
        summary = _as_text(getattr(result, "output", ""))
        if limiter.count_tokens(summary) > threshold:
            summary = limiter.truncate_text(summary, threshold)
        return summary
    except Exception as e:
        zrb_print(stylize_error(f"  Error during summarization: {e}"), plain=True)
        raise


async def summarize_long_text(
    text: str,
    agent: Any,
    limiter: LLMLimiter,
    threshold: int,
    depth: int = 0,
    spent: "UsageTotals | None" = None,
) -> str:
    if depth > 5:
        return limiter.truncate_text(text, threshold)
    # Use 70% of threshold for chunks to leave room for consolidation
    chunk_limit = max(1, int(threshold * 0.7))
    summaries = await _summarize_chunks(text, agent, limiter, chunk_limit, spent)
    if not summaries:
        return "[No summary generated]"
    if len(summaries) == 1:
        final_summary = summaries[0]
    else:
        final_summary = await _consolidate(
            summaries, text, agent, limiter, threshold, depth, spent
        )
    if limiter.count_tokens(final_summary) > threshold:
        return limiter.truncate_text(final_summary, threshold)
    return final_summary


async def _run_agent_with_retry(
    agent: Any, text: str, spent: "UsageTotals | None" = None
) -> Any:
    """Run ``agent.run(text)`` with retry for transient API errors (5xx, 429).

    *spent* is the compaction's running total, folded into whenever a call
    comes back: a summarizer call is not a turn, so nothing in the run loop
    ever sees it, and the numbers would otherwise be spent and forgotten.
    """
    max_retries = CFG.LLM_API_MAX_RETRIES
    max_wait = CFG.LLM_API_MAX_WAIT
    last_error = None
    for attempt in range(max_retries + 1):
        try:
            result = await agent.run(text)
        except Exception as e:
            last_error = e
            if attempt < max_retries and is_retryable_error(e):
                wait = get_retry_wait(e, attempt + 1, max_wait)
                zrb_print(
                    stylize_error(
                        f"  Retrying summarization after {wait:.0f}s"
                        f" (attempt {attempt + 1}/{max_retries})..."
                    ),
                    plain=True,
                )
                await asyncio.sleep(wait)
                continue
            raise
        _add_spend(spent, result)
        # The compaction's own line is a total, which says what replacing a
        # history cost and not what it paid for. A chunk that resent a rewritten
        # prefix is visible in the request rows and invisible in that total.
        record_standalone_requests(
            result, REASON_SUMMARIZER, component=COMPONENT_SUMMARIZER
        )
        return result
    # Reached only when max_retries < 0, so last_error is None.
    raise last_error or RuntimeError("Summarization failed without an error")


def _add_spend(spent: "UsageTotals | None", result: object) -> None:
    """Fold one call's numbers into the compaction's total, when one is kept."""
    if spent is None:
        return
    usage = getattr(result, "usage", None)
    if usage is None:
        return
    model_name = getattr(getattr(result, "response", None), "model_name", "")
    spent.add(usage, model=model_name if isinstance(model_name, str) else "")


async def _summarize_chunks(
    text: str,
    agent: Any,
    limiter: LLMLimiter,
    chunk_limit: int,
    spent: "UsageTotals | None" = None,
) -> list[str]:
    """Summarize `text` one `chunk_limit`-sized piece at a time."""
    remaining_text = text
    summaries: list[str] = []
    while remaining_text:
        chunk = limiter.truncate_text(remaining_text, chunk_limit)
        try:
            result = await _run_agent_with_retry(
                agent, f"Summarize this part of a document:\n\n{chunk}", spent
            )
        except Exception as e:
            zrb_print(
                stylize_error(f"  Error during chunk summarization: {e}"), plain=True
            )
            raise
        summaries.append(
            limiter.truncate_text(_as_text(getattr(result, "output", "")), chunk_limit)
        )
        remaining_text = remaining_text[len(chunk) :]
        if not remaining_text.strip():
            break
    return summaries


async def _consolidate(
    summaries: list[str],
    text: str,
    agent: Any,
    limiter: LLMLimiter,
    threshold: int,
    depth: int,
    spent: "UsageTotals | None" = None,
) -> str:
    """Fold the per-chunk summaries into one.

    Recurses on overflow only while the summaries are shorter than *text*, so
    the recursion always makes progress.
    """
    summaries_text = "\n".join(summaries)
    summaries_tokens = limiter.count_tokens(summaries_text)
    if summaries_tokens > threshold * 0.9 and summaries_tokens < limiter.count_tokens(
        text
    ):
        return await summarize_long_text(
            summaries_text, agent, limiter, threshold, depth + 1, spent
        )
    try:
        consolidated = await _run_agent_with_retry(
            agent,
            "Consolidate these partial summaries into a single, cohesive "
            f"summary:\n\n{summaries_text}",
            spent,
        )
    except Exception as e:
        zrb_print(stylize_error(f"  Error during consolidation: {e}"), plain=True)
        raise
    return _as_text(getattr(consolidated, "output", ""))


def _as_text(output: Any) -> str:
    """An agent's `output` as a string, with `None` flattened to empty."""
    if isinstance(output, str):
        return output
    return str(output) if output is not None else ""
