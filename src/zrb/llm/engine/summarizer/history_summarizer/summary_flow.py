"""The compaction flow: the messages, the summary, and the split that keeps."""

import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from zrb.config.config import CFG
from zrb.context.any_context import zrb_print
from zrb.llm.capabilities.prompt.memory_context import reset_shown_after_compaction
from zrb.llm.contracts.config.limiter import LLMLimiter
from zrb.llm.contracts.config.limiter import llm_limiter as default_llm_limiter
from zrb.llm.contracts.memory.render import MEMORY_OPEN
from zrb.llm.contracts.shared.usage_log import (
    CompactionDetail,
    UsageTotals,
)
from zrb.llm.engine.agent.summarizer import create_conversational_summarizer_agent
from zrb.llm.engine.summarizer.history_splitter import (
    count_history_tokens,
    count_tail_tokens,
    split_history,
    tail_budgets,
)
from zrb.llm.engine.summarizer.history_summarizer.compaction_split import (
    CompactionSplit,
    create_compaction_split,
)
from zrb.llm.engine.summarizer.history_summarizer.compaction_usage import (
    record_compaction_usage,
)
from zrb.llm.engine.summarizer.history_summarizer.history_assembly import (
    assemble_summarized_history,
    clipped_tail,
    create_summary_model_request,
    resolve_session_name,
    verbatim_prefix,
    without_prior_summaries,
)
from zrb.llm.engine.summarizer.history_summarizer.summary_fitting import (
    FittedSummary,
    create_fitted_summary,
    render_summary_content,
)
from zrb.llm.engine.summarizer.message_processor import (
    process_message_for_summarization,
)
from zrb.llm.engine.summarizer.verbatim_archive import (
    archive_verbatim_history,
    verbatim_archive_path,
)
from zrb.util.cli.style import stylize_error, stylize_warning

if TYPE_CHECKING:
    from pydantic_ai.models import Model

    from zrb.llm.contracts.shared.request_snapshot import ForkPoint
    from zrb.llm.contracts.types import ModelMessage
else:
    ModelMessage = Any


async def summarize_messages(
    messages: "list[ModelMessage]",
    agent: Any = None,
    limiter: "LLMLimiter | None" = None,
    message_token_threshold: int | None = None,
    conversational_token_threshold: int | None = None,
    session_name: str | None = None,
    history_dir: str | None = None,
) -> "list[ModelMessage]":
    """Prune individual tool results that exceed the token threshold.

    Pruning is deterministic, so `agent` is unused; it stays in the signature
    because callers (and tests) still build the processor around it.
    """
    try:
        llm_limiter = limiter or default_llm_limiter
        if message_token_threshold is None:
            message_token_threshold = CFG.LLM_MESSAGE_SUMMARIZATION_TOKEN_THRESHOLD
        if conversational_token_threshold is None:
            conversational_token_threshold = (
                CFG.LLM_CONVERSATIONAL_SUMMARIZATION_TOKEN_THRESHOLD
            )
        return [
            await process_message_for_summarization(
                message,
                agent,
                llm_limiter,
                message_token_threshold,
                conversational_token_threshold,
                session_name=session_name,
                history_dir=history_dir,
            )
            for message in messages
        ]
    except Exception as e:
        zrb_print(stylize_error(f"  Error in summarize_messages: {e}"), plain=True)
        return messages


async def summarize_history(
    messages: "list[ModelMessage]",
    agent: Any = None,
    summary_window: int | None = None,
    limiter: "LLMLimiter | None" = None,
    conversational_token_threshold: int | None = None,
    force: bool = False,
    session_name: "str | Callable[[], str | None] | None" = None,
    history_dir: str | None = None,
    verbatim_source: "list[ModelMessage] | None" = None,
    tail_budget_ratio: float | None = None,
    compaction: "CompactionDetail | None" = None,
) -> "list[ModelMessage]":
    """Replace older messages with a summary, keeping a recent tail.

    The tail is the newest turns that fit the summarizer's token budget — the
    share `LLM_HISTORY_TAIL_BUDGET_RATIO` sets, overridable per call through
    `tail_budget_ratio` — capped by `summary_window` messages. `force=True`
    compresses even within limits (``/compress``). The memory block is
    re-seeded into the summary.

    The tail is kept verbatim but not hidden from the summarizer: the snapshot
    is written from the whole conversation, so its `<where_we_are>`, `<now>` and
    `<next>` describe the end of it rather than the moment the split fell on.

    The replaced messages are archived verbatim once the replacement is ready,
    and the summary names the archive when it was written. `verbatim_source` is
    the history before the caller's own fat-message pass, so the archive keeps
    the tool's output rather than the summary of it; it is used only when it
    lines up with `messages`.

    *compaction* is why this ran, and rides on the usage line so `/usage` can
    report it beside the cost.

    The summary continues the conversation's last request when a request
    recorded in this process sent exactly this history, on the summarizer's
    model: the provider reads the conversation from its cache. Otherwise the
    conversation is quoted as text and summarized in one call at full price. A
    compaction always writes its summary; it never waits for a better turn.
    """
    # The compaction's own charge, written once it is over: the calls happen at
    # the leaves of this call tree and nothing else in a run ever sees them.
    spent = UsageTotals()
    started_at = time.monotonic()
    result = messages
    llm_limiter = limiter or default_llm_limiter
    try:
        conversational_token_threshold, summary_window, tail_budget_ratio = (
            _resolve_compaction_limits(
                conversational_token_threshold, summary_window, tail_budget_ratio
            )
        )
        summarizer_agent = agent or create_conversational_summarizer_agent()
        session = resolve_session_name(session_name, messages)
        fork = find_compaction_fork(
            messages, verbatim_source, getattr(summarizer_agent, "model", None)
        )
        split = _split_for_compaction(
            messages,
            summary_window,
            llm_limiter,
            conversational_token_threshold,
            tail_budget_ratio,
            force,
        )
        if split is None:
            return messages
        result = await _replace_with_summary(
            messages,
            split,
            fork,
            summarizer_agent,
            llm_limiter,
            conversational_token_threshold,
            verbatim_source,
            verbatim_archive_path(session, history_dir),
            spent,
        )
        return result
    except Exception as e:
        zrb_print(stylize_error(f"  Error in summarize_history: {e}"), plain=True)
        # The screen is gone once the chat scrolls; a compaction that failed must
        # leave its reason where the fire line and "reached no model" already are.
        CFG.LOGGER.warning(
            "Compaction failed, so %d messages were left as they were: %s",
            len(messages or ()),
            e,
        )
        return messages
    finally:
        record_compaction_usage(
            spent,
            session_name,
            messages,
            started_at,
            compaction,
            result,
            limiter=llm_limiter,
        )


def find_compaction_fork(
    messages: "list[ModelMessage]",
    verbatim_source: "list[ModelMessage] | None",
    model: "str | Model | None",
) -> "ForkPoint | None":
    """The recorded request this summary can read from the cache, else None.

    A request this history continues exactly is forked whole. A history that has
    moved on — a compaction at a turn's start sees the prompt that opened the
    turn, one message past the request — is forked when it still holds that whole
    recorded conversation: a provider matches leading bytes, so everything the
    request sent is read at cache price and the history that follows is sent as
    it stands. A history holding no recorded conversation whole is quoted as
    text, because the snapshot would lend it another request's instructions,
    tools and settings.

    It can be forked at all when the summarizer runs on *model*, the one the
    request was sent to: a cache belongs to one model.

    A result the last turn produced went out raw, because pruning runs once, at
    a turn's start, so the request matches *verbatim_source*, the history before
    this compaction's pruning pass. A result pruned at an earlier turn's start
    went out pruned and is stored that way, so both copies match. *messages*, the
    pruned copy, is tried second.
    """
    # lazy: heavy third-party — the snapshot registry loads pydantic-ai, which a
    # module imported at CLI start should not pay for.
    from zrb.llm.contracts.shared.request_snapshot import (
        ForkPoint,
        describe_fork_mismatch,
        describe_history_divergence,
        find_extended_request,
        find_request_for,
    )

    # The raw copy first: it is the history the last turn's request was cut from.
    # The pruned copy differs from it wherever this turn's pruning rewrote a
    # result, and a recorded request holding the raw result is not a prefix of it.
    candidates = [verbatim_source, messages] if verbatim_source else [messages]
    snapshot = next(
        (found for found in map(find_request_for, candidates) if found is not None),
        None,
    )
    if snapshot is not None:
        point = ForkPoint.continuing(snapshot)
    else:
        point = next(
            (found for found in map(find_extended_request, candidates) if found),
            None,
        )
    if point is None:
        CFG.LOGGER.warning(
            "Compaction cannot fork a request, so the summary is written from "
            "the quoted history: %s.",
            describe_history_divergence(candidates[0]),
        )
        return None
    mismatch = describe_fork_mismatch(point.snapshot, model)
    if mismatch is not None:
        CFG.LOGGER.warning(
            "Compaction cannot fork a request, so the summary is written from "
            "the quoted history: %s.",
            mismatch,
        )
        return None
    return point


def warn_forced_compaction(command: str, messages: int) -> None:
    """Say a person asked for this compaction, since no limit answers for it.

    The trigger's fire line only speaks for a threshold or a window; a typed
    `/compress` reaches the summarizer without either, and a compaction that
    appears in the log with no reason would read as one the trigger decided.
    *command* is one of the configured `/compress` commands, never free text.
    """
    CFG.LOGGER.warning(
        "Compaction forced by %s: %d messages in the history", command, messages
    )


async def _replace_with_summary(
    messages: "list[ModelMessage]",
    split: "CompactionSplit",
    fork: "ForkPoint | None",
    summarizer_agent: object,
    limiter: "LLMLimiter",
    conversational_token_threshold: int,
    verbatim_source: "list[ModelMessage] | None",
    archive_path: str,
    spent: UsageTotals,
) -> "list[ModelMessage]":
    """The history with *split*'s head replaced by a summary, else *messages*."""
    _print_split(messages, split, limiter)
    fitted = await create_fitted_summary(
        fork,
        messages,
        summarizer_agent,
        limiter,
        conversational_token_threshold,
        archive_path=archive_path,
        spent=spent,
    )
    if fitted is None:
        return messages
    if not fitted.model_text:
        _warn_empty_summary()
        return messages
    replacement = _assemble_replacement(
        create_summary_model_request(fitted.render()), messages, split, limiter
    )
    # The summary is in: the claims the dropped messages showed are gone, and
    # the carried block shows its own only if the cap kept it.
    reset_shown_after_compaction(block_carried=MEMORY_OPEN in fitted.carried_block)
    return _archive_replaced_messages(
        replacement,
        fitted,
        messages,
        split,
        verbatim_source,
        archive_path,
        limiter,
    )


def _resolve_compaction_limits(
    threshold: int | None, window: int | None, tail_ratio: float | None
) -> "tuple[int, int, float]":
    """The compaction's limits, each from its setting when the caller gave none."""
    return (
        (
            CFG.LLM_CONVERSATIONAL_SUMMARIZATION_TOKEN_THRESHOLD
            if threshold is None
            else threshold
        ),
        CFG.LLM_HISTORY_SUMMARIZATION_WINDOW if window is None else window,
        CFG.LLM_HISTORY_TAIL_BUDGET_RATIO if tail_ratio is None else tail_ratio,
    )


def _split_for_compaction(
    messages: "list[ModelMessage]",
    summary_window: int,
    limiter: "LLMLimiter",
    conversational_token_threshold: int,
    tail_budget_ratio: float,
    force: bool,
) -> "CompactionSplit | None":
    """How to divide *messages*, or None when there is nothing to replace."""
    to_summarize, to_keep = split_history(
        messages,
        summary_window,
        limiter,
        conversational_token_threshold,
        tail_budget_ratio=tail_budget_ratio,
        tail_max_tokens=CFG.LLM_HISTORY_TAIL_MAX_TOKENS,
    )
    _warn_on_empty_kept_tail(
        messages, to_keep, limiter, conversational_token_threshold, tail_budget_ratio
    )
    if not to_summarize:
        if not force:
            return None
        to_summarize, to_keep = messages, []
    return create_compaction_split(messages, to_summarize, to_keep)


def _warn_on_empty_kept_tail(
    messages: "list[ModelMessage]",
    to_keep: "list[ModelMessage]",
    limiter: "LLMLimiter",
    conversational_token_threshold: float,
    tail_budget_ratio: float,
) -> None:
    """Say so when the split kept nothing although the newest message fits.

    Keeping nothing is the right answer when the newest message alone overruns
    even the looser retry budget, and wrong otherwise: a zero printed in the
    banner's own style is indistinguishable from a deliberately small tail.
    Measured with the content counter directly, so a fault inside the tail
    measurement cannot hide here as well.
    """
    if to_keep or not messages or type(limiter) is not LLMLimiter:
        return
    _, retry_budget = tail_budgets(
        conversational_token_threshold,
        tail_budget_ratio,
        CFG.LLM_HISTORY_TAIL_MAX_TOKENS,
    )
    if limiter.count_content_tokens(messages[-1:]) > retry_budget:
        return
    zrb_print(
        stylize_warning(
            "  Warning: no tail was kept although the newest message alone fits "
            "the budget; the tail measurement is reporting a size the tail does "
            "not have."
        ),
        plain=True,
    )


def _print_split(
    messages: "list[ModelMessage]",
    split: "CompactionSplit",
    limiter: "LLMLimiter",
) -> None:
    """The banner: what is replaced, what is read, and what is kept.

    The tail is kept verbatim and read by the summarizer as well, so the count
    read is named whenever a tail exists.
    """
    read_note = f", reading all {len(messages)}" if split.to_keep else ""
    zrb_print(
        stylize_warning(
            f"  Summarizing {len(split.to_summarize)} messages "
            f"({count_history_tokens(limiter, split.to_summarize)} tokens)"
            f"{read_note}; keeping {len(split.to_keep)} verbatim "
            f"({count_tail_tokens(limiter, split.to_keep)} tokens)."
        ),
        plain=True,
    )


def _warn_empty_summary() -> None:
    zrb_print(
        stylize_warning(
            "  Warning: summary came back empty; keeping the history as it is."
        ),
        plain=True,
    )


def _assemble_replacement(
    summary_message: "ModelMessage",
    messages: "list[ModelMessage]",
    split: "CompactionSplit",
    limiter: "LLMLimiter",
) -> "list[ModelMessage]":
    return assemble_summarized_history(
        summary_message,
        messages,
        split.to_keep,
        split.verbatim_tail_message,
        split.structured_tail,
        limiter,
    )


def _archive_replaced_messages(
    replacement: "list[ModelMessage]",
    fitted: "FittedSummary",
    messages: "list[ModelMessage]",
    split: "CompactionSplit",
    verbatim_source: "list[ModelMessage] | None",
    archive_path: str,
    limiter: "LLMLimiter",
) -> "list[ModelMessage]":
    """Archive replaced messages verbatim, or drop the pointer when that fails."""
    to_keep = split.to_keep
    kept_verbatim = to_keep[: len(to_keep) - len(split.structured_tail)]
    archived = without_prior_summaries(
        verbatim_prefix(split.to_summarize, messages, verbatim_source)
        + clipped_tail(kept_verbatim, len(to_keep), messages, verbatim_source)
    )
    if not archived:
        return _without_archive_pointer(fitted, messages, split, limiter)
    if not fitted.archive_note:
        zrb_print(
            stylize_warning(
                "  Warning: the archive pointer does not fit beside the "
                "summary, so the replaced messages were not archived; the "
                "summary is now their only copy."
            ),
            plain=True,
        )
        return replacement
    written = archive_verbatim_history(
        archived, path=archive_path, tokens=limiter.count_tokens(archived)
    )
    if written is not None:
        return replacement
    zrb_print(
        stylize_warning(
            "  Warning: the verbatim archive could not be written; the summary "
            "goes out without a pointer to it."
        ),
        plain=True,
    )
    return _without_archive_pointer(fitted, messages, split, limiter)


def _without_archive_pointer(
    fitted: "FittedSummary",
    messages: "list[ModelMessage]",
    split: "CompactionSplit",
    limiter: "LLMLimiter",
) -> "list[ModelMessage]":
    """The replacement the cap approved, minus the pointer to an unwritten archive.

    Dropping the pointer can only make the block smaller than the cap measured.
    """
    summary_message = create_summary_model_request(
        render_summary_content(fitted.model_text, fitted.carried_block, "")
    )
    return _assemble_replacement(summary_message, messages, split, limiter)
