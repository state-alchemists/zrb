"""The trigger that decides when a history is compacted."""

from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from zrb.config.config import CFG
from zrb.config.helper import (
    CONVERSATIONAL_TRIGGER_DEFAULT_CEILING,
    get_max_token_threshold,
)
from zrb.context.any_context import zrb_print
from zrb.llm.contracts.config.limiter import LLMLimiter, is_pinned
from zrb.llm.contracts.config.limiter import llm_limiter as default_llm_limiter
from zrb.llm.contracts.shared.agent_state import get_current_model
from zrb.llm.contracts.shared.usage_log import (
    LIMIT_BOTH,
    LIMIT_MESSAGE,
    LIMIT_TOKEN,
    CompactionDetail,
)
from zrb.llm.engine.agent.summarizer import create_conversational_summarizer_agent
from zrb.llm.engine.summarizer.cold_cache_mask import (
    mask_cold_tool_results,
    seconds_since_last_response,
)
from zrb.llm.engine.summarizer.history_splitter import split_history
from zrb.llm.engine.summarizer.history_summarizer.history_assembly import (
    resolve_session_name,
)
from zrb.llm.engine.summarizer.history_summarizer.summary_flow import (
    summarize_history,
    summarize_messages,
)
from zrb.util.cli.style import stylize_error, stylize_warning

if TYPE_CHECKING:
    from pydantic_ai import Agent

    from zrb.llm.contracts.types import ModelMessage
else:
    ModelMessage = Any

# Mirrors LLM_CONVERSATIONAL_SUMMARIZATION_TOKEN_THRESHOLD's default ratio (0.75).
_CONVERSATIONAL_TRIGGER_RATIO = 0.75


def create_summarizer_history_processor(
    conversational_agent: Any = None,
    message_agent: Any = None,
    limiter: "LLMLimiter | None" = None,
    conversational_token_threshold: int | None = None,
    message_token_threshold: int | None = None,
    summary_window: int | None = None,
    session_name: "str | Callable[[], str | None] | None" = None,
    history_dir: str | None = None,
) -> "Callable[[list[ModelMessage]], Awaitable[list[ModelMessage]]]":
    """Create a history processor that auto-summarizes history past its thresholds.

    `session_name` names the conversation's verbatim archive, so what a
    compaction replaces stays readable afterwards when that write succeeds; a
    callable is resolved per call so a rename is followed. Left as `None`, the
    name is derived from the conversation's opening message, so callers that
    cannot say who they are still do not share one archive. `history_dir` is the
    directory the history manager stores conversations in, so the archive sits
    beside them.
    """
    llm_limiter = limiter or default_llm_limiter
    # A deliberately chosen threshold stays fixed; otherwise the trigger is
    # recomputed on every call against the run's actual model (`/model`
    # included) rather than baked in from a model-blind CFG default.
    auto_conversational_threshold = not _is_conversational_trigger_configured(
        conversational_token_threshold
    )
    conversational_token_threshold, message_token_threshold, summary_window = (
        _resolve_default_limits(
            conversational_token_threshold, message_token_threshold, summary_window
        )
    )

    async def process_history(
        messages: "list[ModelMessage]", system_prompt_overhead: int = 0
    ) -> "list[ModelMessage]":
        active_conversational_agent = (
            conversational_agent or _create_summarizer_agent_or_none()
        )
        active_conversational_threshold = (
            _computed_conversational_threshold(llm_limiter)
            if auto_conversational_threshold
            else conversational_token_threshold
        )
        # Snapshot before pruning: the archive must hold the text the
        # conversation had, not the pruned head and tail.
        verbatim_source: "list[ModelMessage]" = list(messages)
        # Read here, on the history as it arrived: a compaction writes a fresh
        # summary message, and the gap is the quiet before this turn.
        gap_seconds = seconds_since_last_response(messages)
        resolved_session = resolve_session_name(session_name, messages)
        pruned = await summarize_messages(
            messages,
            agent=message_agent,
            limiter=llm_limiter,
            message_token_threshold=message_token_threshold,
            conversational_token_threshold=active_conversational_threshold,
            session_name=resolved_session,
            history_dir=history_dir,
        )
        if active_conversational_agent is None:
            return _mask_cold_history(
                pruned, llm_limiter, gap_seconds, resolved_session, history_dir
            )
        compressed = await _maybe_compress_history(
            pruned,
            agent=active_conversational_agent,
            summary_window=summary_window,
            limiter=llm_limiter,
            conversational_token_threshold=active_conversational_threshold,
            system_prompt_overhead=system_prompt_overhead,
            tail_budget_ratio=CFG.LLM_HISTORY_TAIL_BUDGET_RATIO,
            session_name=session_name,
            history_dir=history_dir,
            verbatim_source=verbatim_source,
        )
        return _mask_cold_history(
            compressed, llm_limiter, gap_seconds, resolved_session, history_dir
        )

    return process_history


def _mask_cold_history(
    messages: "list[ModelMessage]",
    limiter: "LLMLimiter",
    gap_seconds: float | None,
    session_name: str,
    history_dir: str | None,
) -> "list[ModelMessage]":
    """Mask old tool results when the quiet before this turn outlasted the cache.

    Runs after the compaction decision so a summary is still written from the
    full tool results. A file or encoding error is not raised into the turn: a
    history that cannot be masked is sent as it is.
    """
    try:
        outcome = mask_cold_tool_results(
            messages,
            limiter,
            gap_seconds=gap_seconds,
            session_name=session_name,
            history_dir=history_dir,
        )
    except (OSError, ValueError, TypeError) as e:
        CFG.LOGGER.warning("Cold-cache masking skipped: %s", e)
        return messages
    if outcome.masked_results:
        CFG.LOGGER.warning(
            "Cold-cache mask: %d tool results masked, ~%d tokens freed, after "
            "%.0f idle seconds",
            outcome.masked_results,
            outcome.masked_tokens,
            gap_seconds or 0.0,
        )
        zrb_print(
            stylize_warning(
                f"  Provider cache has lapsed ({(gap_seconds or 0) / 60:.0f} min "
                f"idle): masked {outcome.masked_results} old tool results "
                f"(~{outcome.masked_tokens} tokens)."
            ),
            plain=True,
        )
    return outcome.messages


async def compact_idle_history(
    messages: "list[ModelMessage]",
    limiter: "LLMLimiter | None" = None,
    threshold_ratio: float | None = None,
    session_name: "str | Callable[[], str | None] | None" = None,
    history_dir: str | None = None,
) -> "list[ModelMessage]":
    """Compact a quiet history that is near its trigger; return any other as it is.

    The trigger fires at the start of a turn, which is the worst moment for a
    history that has sat quiet: the provider's prefix cache has lapsed, so the
    turn re-reads the whole conversation cold and then pays for the summary on
    top. Run while the chat is still quiet, the same summary forks the turn's
    last request and reads it from the cache, and the next turn opens on the
    compacted history. Only a history that was going to be compacted soon is
    worth it: below *threshold_ratio* of the trigger
    (`LLM_IDLE_COMPACTION_THRESHOLD_RATIO`) the summary and the detail it drops
    buy nothing, and the history comes back unchanged.

    Measured as the trigger measures it — the history's tokens against the
    conversational threshold, computed for the run's model when it is not
    configured. No system prompt is measured outside a turn, so the gate is the
    share of the whole threshold.

    The history goes to `summarize_history` as the turn left it, unpruned: that
    is the copy the turn's last request sent, and the copy a fork can match.
    """
    llm_limiter = limiter or default_llm_limiter
    ratio = _clamp_idle_ratio(
        CFG.LLM_IDLE_COMPACTION_THRESHOLD_RATIO
        if threshold_ratio is None
        else threshold_ratio
    )
    threshold = (
        CFG.LLM_CONVERSATIONAL_SUMMARIZATION_TOKEN_THRESHOLD
        if _is_conversational_trigger_configured(None)
        else _computed_conversational_threshold(llm_limiter)
    )
    gate_tokens = int(ratio * threshold)
    current_tokens = llm_limiter.count_tokens(messages) if messages else 0
    if not messages or current_tokens < gate_tokens:
        return messages
    _report_idle_compaction_start(current_tokens, gate_tokens, threshold)
    # No agent is passed: `summarize_history` builds the conversation's own, and
    # a summarizer that cannot be built leaves the history as it is.
    return await summarize_history(
        messages,
        limiter=llm_limiter,
        conversational_token_threshold=threshold,
        session_name=session_name,
        history_dir=history_dir,
        compaction=CompactionDetail.idle(current_tokens, gate_tokens, len(messages)),
    )


def _resolve_default_limits(
    conversational_token_threshold: int | None,
    message_token_threshold: int | None,
    summary_window: int | None,
) -> tuple[int, int, int]:
    return (
        (
            CFG.LLM_CONVERSATIONAL_SUMMARIZATION_TOKEN_THRESHOLD
            if conversational_token_threshold is None
            else conversational_token_threshold
        ),
        (
            CFG.LLM_MESSAGE_SUMMARIZATION_TOKEN_THRESHOLD
            if message_token_threshold is None
            else message_token_threshold
        ),
        (
            CFG.LLM_HISTORY_SUMMARIZATION_WINDOW
            if summary_window is None
            else summary_window
        ),
    )


def _create_summarizer_agent_or_none() -> "Agent[None, str] | None":
    """A fresh conversational agent, so `/model small` takes effect at once.

    Pruning needs no agent; only compaction does, so a construction failure
    (a provider with no credentials) costs the summary, not the pruning.
    """
    try:
        return create_conversational_summarizer_agent()
    except Exception as e:
        zrb_print(
            stylize_error(
                "  Conversation summarizer unavailable; tool results are "
                f"still pruned and the history is not compacted: {e}"
            ),
            plain=True,
        )
        return None


async def _maybe_compress_history(
    messages: "list[ModelMessage]",
    agent: Any,
    summary_window: int,
    limiter: "LLMLimiter",
    conversational_token_threshold: int,
    system_prompt_overhead: int,
    tail_budget_ratio: float,
    session_name: "str | Callable[[], str | None] | None" = None,
    history_dir: str | None = None,
    verbatim_source: "list[ModelMessage] | None" = None,
) -> "list[ModelMessage]":
    """Compress history when it exceeds the token/window threshold.

    *tail_budget_ratio* is the share of the threshold the kept tail may fill;
    it is what `LLM_HISTORY_TAIL_BUDGET_RATIO` sets, and `split_history` clamps
    it into a range that still leaves a tail and still leaves headroom.
    """
    try:
        return await _compress_over_limit_history(
            messages,
            agent,
            summary_window,
            limiter,
            conversational_token_threshold,
            system_prompt_overhead,
            tail_budget_ratio,
            session_name,
            history_dir,
            verbatim_source,
        )
    except Exception as e:
        zrb_print(
            stylize_error(f"  Error processing history in history processor: {e}"),
            plain=True,
        )
        return messages


async def _compress_over_limit_history(
    messages: "list[ModelMessage]",
    agent: object,
    summary_window: int,
    limiter: "LLMLimiter",
    conversational_token_threshold: int,
    system_prompt_overhead: int,
    tail_budget_ratio: float,
    session_name: "str | Callable[[], str | None] | None",
    history_dir: str | None,
    verbatim_source: "list[ModelMessage] | None",
) -> "list[ModelMessage]":
    adjusted_threshold = max(1, conversational_token_threshold - system_prompt_overhead)
    current_tokens = limiter.count_tokens(messages)
    is_short_enough = len(messages) <= summary_window
    is_within_tokens = current_tokens <= adjusted_threshold
    if is_short_enough and is_within_tokens:
        return messages
    if not _is_compaction_worthwhile(
        messages,
        is_within_tokens,
        summary_window,
        limiter,
        adjusted_threshold,
        tail_budget_ratio,
    ):
        return messages

    reason = _limit_reached(is_short_enough, is_within_tokens)
    _report_compaction_start(
        reason=reason,
        current_tokens=current_tokens,
        adjusted_threshold=adjusted_threshold,
        conversational_token_threshold=conversational_token_threshold,
        system_prompt_overhead=system_prompt_overhead,
        message_count=len(messages),
        summary_window=summary_window,
    )
    result = await summarize_history(
        messages,
        agent=agent,
        summary_window=summary_window,
        limiter=limiter,
        conversational_token_threshold=adjusted_threshold,
        session_name=session_name,
        history_dir=history_dir,
        tail_budget_ratio=tail_budget_ratio,
        verbatim_source=verbatim_source,
        compaction=CompactionDetail(
            reason=reason,
            history_tokens=current_tokens,
            allowed_tokens=adjusted_threshold,
            prompt_tokens=system_prompt_overhead,
            messages=len(messages),
            window=summary_window,
        ),
    )
    _report_compaction_outcome(
        result=result,
        original_messages=messages,
        limiter=limiter,
        current_tokens=current_tokens,
        conversational_token_threshold=conversational_token_threshold,
    )
    return result


def _is_compaction_worthwhile(
    messages: "list[ModelMessage]",
    is_within_tokens: bool,
    summary_window: int,
    limiter: "LLMLimiter",
    adjusted_threshold: int,
    tail_budget_ratio: float,
) -> bool:
    """Whether compacting frees enough; a history over its tokens always does.

    A history over only its message window must free at least 30% of the token
    threshold to be worth a summary call.
    """
    to_summarize, _ = split_history(
        messages,
        summary_window,
        limiter,
        adjusted_threshold,
        tail_budget_ratio=tail_budget_ratio,
        tail_max_tokens=CFG.LLM_HISTORY_TAIL_MAX_TOKENS,
    )
    return (
        not is_within_tokens
        or limiter.count_tokens(to_summarize) >= 0.3 * adjusted_threshold
    )


def _limit_reached(is_short_enough: bool, is_within_tokens: bool) -> str:
    """Which limit a compaction is answering, named for the log line.

    Both checks run on every fire, and a history can cross the two at once, so
    the line says which rather than leaving a reader to guess from the numbers.
    """
    if is_short_enough:
        return LIMIT_TOKEN
    if is_within_tokens:
        return LIMIT_MESSAGE
    return LIMIT_BOTH


def _report_compaction_start(
    *,
    reason: str,
    current_tokens: int,
    adjusted_threshold: int,
    conversational_token_threshold: int,
    system_prompt_overhead: int,
    message_count: int,
    summary_window: int,
) -> None:
    zrb_print(
        stylize_warning(
            (
                f"\n  History limits exceeded (tokens: {current_tokens}/{adjusted_threshold}, "
                f"messages: {message_count}/{summary_window}). "
                "Compressing conversation..."
            )
        ),
        plain=True,
    )
    CFG.LOGGER.warning(
        "Compaction fired on the %s limit: %d tokens against %d allowed "
        "(%d trigger less a %d system prompt), %d messages against a %d window",
        reason,
        current_tokens,
        adjusted_threshold,
        conversational_token_threshold,
        system_prompt_overhead,
        message_count,
        summary_window,
    )


def _report_compaction_outcome(
    *,
    result: "list[ModelMessage]",
    original_messages: "list[ModelMessage]",
    limiter: "LLMLimiter",
    current_tokens: int,
    conversational_token_threshold: int,
) -> None:
    if result != original_messages:
        new_tokens = limiter.count_tokens(result)
        CFG.LOGGER.warning(
            "Compaction finished: %d tokens left, from %d",
            new_tokens,
            current_tokens,
        )
        zrb_print(
            stylize_warning(
                f"  Conversation compressed "
                f"({new_tokens}/{conversational_token_threshold})"
            ),
            plain=True,
        )
    else:
        zrb_print(
            stylize_warning(
                "  Conversation compression produced no change (API error or empty input)"
            ),
            plain=True,
        )


def _clamp_idle_ratio(ratio: float) -> float:
    """*ratio* inside 0-1: below 0 means every quiet spell, as 0 does, and a
    gate past the trigger is one only the trigger's own turn would reach."""
    return min(1.0, max(0.0, ratio))


def _report_idle_compaction_start(
    current_tokens: int, gate_tokens: int, threshold: int
) -> None:
    zrb_print(
        stylize_warning(
            f"\n  Quiet with {current_tokens}/{threshold} tokens of history "
            f"(idle gate {gate_tokens}). Compressing conversation before the "
            "provider's cache lapses..."
        ),
        plain=True,
    )
    CFG.LOGGER.warning(
        "Compaction fired on the idle gate: %d tokens against a %d gate "
        "(%d trigger)",
        current_tokens,
        gate_tokens,
        threshold,
    )


def _computed_conversational_threshold(llm_limiter: "LLMLimiter") -> int:
    """The trigger for the run's model when no one configured one."""
    model = get_current_model() or CFG.LLM_MODEL
    context_window = llm_limiter.get_effective_context_window(model)
    # Capped like `LLM_CONVERSATIONAL_SUMMARIZATION_TOKEN_THRESHOLD`'s own
    # default, so a very large window does not raise the trigger above it.
    return min(
        CONVERSATIONAL_TRIGGER_DEFAULT_CEILING,
        get_max_token_threshold(
            _CONVERSATIONAL_TRIGGER_RATIO,
            llm_limiter.max_token_per_minute,
            context_window,
        ),
    )


def _is_conversational_trigger_configured(passed_threshold: int | None) -> bool:
    """Whether the trigger was chosen rather than computed.

    Three ways it is chosen: passed in by the caller, pinned by its own env
    var, or set as `DEFAULT_LLM_CONVERSATIONAL_SUMMARIZATION_TOKEN_THRESHOLD` —
    a `zrb_init.py` default, which `CFG.LLM_...` already reflects. The third is
    why `is_pinned` alone is not enough: recomputing over a project default
    would answer with what the model's window allows instead of the number the
    project asked for, and `explain-config` would go on printing the other one.
    """
    env_key = "LLM_CONVERSATIONAL_SUMMARIZATION_TOKEN_THRESHOLD"
    if is_pinned(passed_threshold, env_key):
        return True
    return bool(
        getattr(CFG, "DEFAULT_LLM_CONVERSATIONAL_SUMMARIZATION_TOKEN_THRESHOLD", "")
    )
