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
from zrb.llm.engine.summarizer.history_splitter import (
    split_history,
)
from zrb.llm.engine.summarizer.history_summarizer.history_assembly import (
    _resolve_session_name,
)
from zrb.llm.engine.summarizer.history_summarizer.summary_flow import (
    is_compaction_deferred,
    summarize_history,
    summarize_messages,
)
from zrb.util.cli.style import stylize_error, stylize_warning

if TYPE_CHECKING:

    from zrb.llm.engine.agent.types import ModelMessage
else:
    ModelMessage = Any

# Mirrors LLM_CONVERSATIONAL_SUMMARIZATION_TOKEN_THRESHOLD's own default ratio
# and its two-bound shape (`config/mixins/llm_content.py`'s
# get_max_token_threshold(ratio, max_token_per_minute, max_token_per_request)):
# the rate-limit budget caps the trigger, with the model's real context window
# standing in for the model-blind request cap. The configured default adds a

# what the split and the retry below measure their tail against, so it stays
# the budget's share whatever the ceiling.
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
    # A threshold passed in, pinned by its own env var, or set as a project
    # default in `zrb_init.py` is a deliberate choice and stays fixed.
    # Otherwise the trigger is recomputed on every call against the run's
    # actual model (`/model` included) rather than baked in once here from a
    # model-blind CFG default.
    auto_conversational_threshold = not _is_conversational_trigger_configured(
        conversational_token_threshold
    )
    if conversational_token_threshold is None:
        conversational_token_threshold = (
            CFG.LLM_CONVERSATIONAL_SUMMARIZATION_TOKEN_THRESHOLD
        )
    if message_token_threshold is None:
        message_token_threshold = CFG.LLM_MESSAGE_SUMMARIZATION_TOKEN_THRESHOLD
    if summary_window is None:
        summary_window = CFG.LLM_HISTORY_SUMMARIZATION_WINDOW

    async def process_history(
        messages: "list[ModelMessage]", system_prompt_overhead: int = 0
    ) -> "list[ModelMessage]":
        # Pruning is deterministic and needs no agent; only compaction does.
        # A fresh conversational agent per call lets `/model small` take effect
        # immediately, and a construction failure (e.g. a provider with no
        # credentials) costs the summary, not the pruning.
        active_conversational_agent = conversational_agent
        if active_conversational_agent is None:
            try:
                active_conversational_agent = create_conversational_summarizer_agent()
            except Exception as e:
                zrb_print(
                    stylize_error(
                        "  Conversation summarizer unavailable; tool results are "
                        f"still pruned and the history is not compacted: {e}"
                    ),
                    plain=True,
                )

        active_conversational_threshold = conversational_token_threshold
        if auto_conversational_threshold:
            model = get_current_model() or CFG.LLM_MODEL
            context_window = llm_limiter.get_effective_context_window(model)
            # The same ceiling `LLM_CONVERSATIONAL_SUMMARIZATION_TOKEN_THRESHOLD`
            # applies to its own default: this recomputation is the one the chat
            # path uses, so leaving it uncapped would let a 500,000-token model
            # compact at 375,000 while the configured default said 200,000.
            active_conversational_threshold = min(
                CONVERSATIONAL_TRIGGER_DEFAULT_CEILING,
                get_max_token_threshold(
                    _CONVERSATIONAL_TRIGGER_RATIO,
                    llm_limiter.max_token_per_minute,
                    context_window,
                ),
            )

        # Snapshot first: fat tool results are pruned in the pass below, and an
        # archive of those would record the pruned head and tail where the tool
        # wrote its output. This is the text the conversation had.
        verbatim_source: "list[ModelMessage]" = list(messages)
        messages = await summarize_messages(
            messages,
            agent=message_agent,
            limiter=llm_limiter,
            message_token_threshold=message_token_threshold,
            conversational_token_threshold=active_conversational_threshold,
            session_name=_resolve_session_name(session_name, messages),
            history_dir=history_dir,
        )

        if active_conversational_agent is None:
            return messages
        return await _maybe_compress_history(
            messages,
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

    return process_history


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
        adjusted_threshold = max(
            1, conversational_token_threshold - system_prompt_overhead
        )

        current_tokens = limiter.count_tokens(messages)
        is_short_enough = len(messages) <= summary_window
        is_within_tokens = current_tokens <= adjusted_threshold
        if is_compaction_deferred(_resolve_session_name(session_name, messages)):
            # A `/compress` that had nothing to fork; summarize_history runs it
            # once this history's request has been recorded.
            return await summarize_history(
                messages,
                agent=agent,
                summary_window=summary_window,
                limiter=limiter,
                conversational_token_threshold=adjusted_threshold,
                session_name=session_name,
                history_dir=history_dir,
                tail_budget_ratio=tail_budget_ratio,
                verbatim_source=verbatim_source,
                compaction=CompactionDetail.forced(len(messages)),
            )
        if is_short_enough and is_within_tokens:
            return messages
        to_summarize, _ = split_history(
            messages,
            summary_window,
            limiter,
            adjusted_threshold,
            tail_budget_ratio=tail_budget_ratio,
            tail_max_tokens=CFG.LLM_HISTORY_TAIL_MAX_TOKENS,
        )
        if (
            is_within_tokens
            and limiter.count_tokens(to_summarize) < 0.3 * adjusted_threshold
        ):
            # Not worth it unless it frees at least 30% of the window.
            return messages

        zrb_print(
            stylize_warning(
                (
                    f"\n  History limits exceeded (tokens: {current_tokens}/{adjusted_threshold}, messages: {len(messages)}/{summary_window}). "
                    "Compressing conversation..."
                )
            ),
            plain=True,
        )
        # The same numbers go to the log, at WARNING because that is the level
        # the file keeps: this is the only durable record of what the trigger
        # saw. The usage log counts the summary call, which is chunked and so
        # smaller than the history; the verbatim header counts only the messages
        # the summary replaced. Neither can say which limit was reached.
        CFG.LOGGER.warning(
            "Compaction fired on the %s limit: %d tokens against %d allowed "
            "(%d trigger less a %d system prompt), %d messages against a %d window",
            _limit_reached(is_short_enough, is_within_tokens),
            current_tokens,
            adjusted_threshold,
            conversational_token_threshold,
            system_prompt_overhead,
            len(messages),
            summary_window,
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
                reason=_limit_reached(is_short_enough, is_within_tokens),
                history_tokens=current_tokens,
                allowed_tokens=adjusted_threshold,
                prompt_tokens=system_prompt_overhead,
                messages=len(messages),
                window=summary_window,
            ),
        )
        if result != messages:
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
        return result
    except Exception as e:
        zrb_print(
            stylize_error(f"  Error processing history in history processor: {e}"),
            plain=True,
        )
        return messages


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
