"""The compaction flow: the messages, the summary, and the split that keeps."""

import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from zrb.config.config import CFG
from zrb.context.any_context import zrb_print
from zrb.llm.contracts.config.limiter import LLMLimiter
from zrb.llm.contracts.config.limiter import llm_limiter as default_llm_limiter
from zrb.llm.contracts.shared.agent_state import get_current_ui
from zrb.llm.contracts.shared.message import (
    pending_tail_start,
)
from zrb.llm.contracts.shared.message_text import render_verbatim_messages
from zrb.llm.contracts.shared.usage_log import (
    COMPONENT_SUMMARIZER,
    KIND_SUMMARIZATION,
    CompactionDetail,
    UsageTotals,
    get_elapsed_ms,
    record_totals,
)
from zrb.llm.engine.agent.summarizer import create_conversational_summarizer_agent
from zrb.llm.engine.summarizer.history_splitter import (
    count_history_tokens,
    count_tail_tokens,
    split_history,
    tail_budgets,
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

    from zrb.llm.contracts.shared.request_snapshot import RequestSnapshot
    from zrb.llm.engine.agent.types import ModelMessage
else:
    ModelMessage = Any

# Mirrors LLM_CONVERSATIONAL_SUMMARIZATION_TOKEN_THRESHOLD's own default ratio
# and its two-bound shape (`config/mixins/llm_content.py`'s
# get_max_token_threshold(ratio, max_token_per_minute, max_token_per_request)):
# the rate-limit budget caps the trigger, with the model's real context window
# standing in for the model-blind request cap. The configured default adds a

from zrb.llm.engine.summarizer.history_summarizer.history_assembly import (
    _assemble_summarized_history,
    _clipped_tail,
    _create_summary_model_request,
    _create_verbatim_tail_model_request,
    _resolve_session_name,
    _verbatim_prefix,
    _without_prior_summaries,
)
from zrb.llm.engine.summarizer.history_summarizer.summary_fitting import (
    _create_summary_parts,
    _FittedSummary,
    _render_summary_content,
)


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

        summarizer_agent = agent
        new_messages = []
        for msg in messages:
            new_msg = await process_message_for_summarization(
                msg,
                summarizer_agent,
                llm_limiter,
                message_token_threshold,
                conversational_token_threshold,
                session_name=session_name,
                history_dir=history_dir,
            )
            new_messages.append(new_msg)
        return new_messages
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
    and the summary names the archive when it was written: a summary is a lossy
    view, the archive is not. `verbatim_source` is the history as it stood
    before the caller's own fat-message pass, so the archive keeps the tool's
    output rather than the summary of it; it is used only when it lines up with
    `messages`.

    *compaction* is why this ran — the limit it answered and what it saw when it
    fired — and it rides on the usage line so `/usage` can report it beside the
    cost. A caller that does not know passes nothing, and the record carries
    nothing.

    The summary continues the conversation's last request, so it is written only
    when a request recorded in this process sent exactly this history, on the
    summarizer's model. Otherwise — a session loaded from disk, a history edited
    since, a `/model` switch — the compaction waits: the history goes out as it
    is, that request is recorded, and the next compaction forks it. A forced one
    that waits is remembered, and runs at the next compaction that can fork.
    """
    # The compaction's own charge, written once it is over: the calls happen at
    # the leaves of this call tree and nothing else in a run ever sees them.
    spent = UsageTotals()
    started_at = time.monotonic()
    try:
        llm_limiter = limiter or default_llm_limiter
        conversational_token_threshold, summary_window, tail_budget_ratio = (
            _configured_limits(
                conversational_token_threshold, summary_window, tail_budget_ratio
            )
        )
        summarizer_agent = agent or create_conversational_summarizer_agent()
        session = _resolve_session_name(session_name, messages)
        fork, force = _fork_or_defer(
            messages, verbatim_source, summarizer_agent, session, force
        )
        if fork is None:
            return messages
        to_summarize, to_keep = split_history(
            messages,
            summary_window,
            llm_limiter,
            conversational_token_threshold,
            tail_budget_ratio=tail_budget_ratio,
            tail_max_tokens=CFG.LLM_HISTORY_TAIL_MAX_TOKENS,
        )
        _warn_when_the_split_kept_nothing(
            messages,
            to_keep,
            llm_limiter,
            conversational_token_threshold,
            tail_budget_ratio,
        )
        if not to_summarize:
            if not force:
                return messages
            to_summarize, to_keep = messages, []
        to_summarize, to_keep, verbatim_tail_message, structured_tail = (
            _prepare_kept_tail(messages, to_summarize, to_keep)
        )
        _print_split(messages, to_summarize, to_keep, llm_limiter)
        archive_path = verbatim_archive_path(session, history_dir)
        fitted = await _create_summary_parts(
            fork,
            summarizer_agent,
            llm_limiter,
            conversational_token_threshold,
            archive_path=archive_path,
            spent=spent,
        )
        if fitted is None:
            # Nothing fits the cap; _create_summary_parts said so.
            return messages
        if not fitted.model_text:
            zrb_print(
                stylize_warning(
                    "  Warning: summary came back empty; keeping the history as it is."
                ),
                plain=True,
            )
            return messages
        summary_message = _create_summary_model_request(fitted.render())
        result = _assemble_summarized_history(
            summary_message,
            messages,
            to_keep,
            verbatim_tail_message,
            structured_tail,
            llm_limiter,
        )
        # Only now, with a summary that replaces the messages in hand: an
        # archive written before a failed summarization would claim messages
        # were replaced while they are still in the history. The kept tail joins
        # it by the message only when rendering it to text lost something (a
        # clipped tool result), and a still-unresolved call's trailing messages
        # stay out because they remain in the history in native form.
        kept_verbatim = to_keep[: len(to_keep) - len(structured_tail)]
        archived = _without_prior_summaries(
            _verbatim_prefix(to_summarize, messages, verbatim_source)
            + _clipped_tail(kept_verbatim, len(to_keep), messages, verbatim_source)
        )
        if not archived:
            # Nothing but prior summaries here, which the archive does not
            # repeat: there is no file to point at.
            return _without_archive_pointer(
                fitted,
                messages,
                to_keep,
                verbatim_tail_message,
                structured_tail,
                llm_limiter,
            )
        if not fitted.archive_note:
            # The cap has room for the summary but not for the pointer beside it,
            # and the pointer is the only record of where an archive went. A file
            # nothing names is one the cleanup may delete while it is still the
            # only copy of these messages, so the rule is the other way round:
            # written only where a summary can point at it.
            zrb_print(
                stylize_warning(
                    "  Warning: the archive pointer does not fit beside the "
                    "summary, so the replaced messages were not archived; the "
                    "summary is now their only copy."
                ),
                plain=True,
            )
            return result
        # The size is counted on `archived`, the list the section renders, so
        # the section's message and token counts describe the same messages.
        written = archive_verbatim_history(
            archived, path=archive_path, tokens=llm_limiter.count_tokens(archived)
        )
        if written is not None:
            return result
        # A pointer to a file nothing was written to would send the next turn
        # after a path that is not there, so the block goes out without it.
        zrb_print(
            stylize_warning(
                "  Warning: the verbatim archive could not be written; the summary "
                "goes out without a pointer to it."
            ),
            plain=True,
        )
        return _without_archive_pointer(
            fitted,
            messages,
            to_keep,
            verbatim_tail_message,
            structured_tail,
            llm_limiter,
        )
    except Exception as e:
        zrb_print(stylize_error(f"  Error in summarize_history: {e}"), plain=True)
        return messages
    finally:
        # Whatever the outcome, the calls were paid for: the summarizer reads the
        # whole conversation before the cap can reject the result.
        _record_compaction(spent, session_name, messages, started_at, compaction)


def find_compaction_fork(
    messages: "list[ModelMessage]",
    verbatim_source: "list[ModelMessage] | None",
    model: "str | Model | None",
) -> "RequestSnapshot | None":
    """The conversation's last request when the summary can continue it, else None.

    It can when the request sent exactly this history and the summarizer runs
    on *model*, the one it was sent to: a cache belongs to one model.

    Which copy of the history the request sent depends on when its fat results
    were pruned. A result the last turn produced went out raw, because pruning
    runs once, at a turn's start: the request matches *verbatim_source*, the
    history before this compaction's pruning pass. A result pruned at an earlier
    turn's start went out pruned and is stored that way, so both copies match.
    *messages*, the pruned copy, is tried second for a caller that has no
    verbatim source or whose history was pruned before it was stored.
    """
    # lazy: heavy third-party — the snapshot registry loads pydantic-ai, which a
    # module imported at CLI start should not pay for.
    from zrb.llm.contracts.shared.request_snapshot import (
        describe_fork_mismatch,
        find_request_for,
    )

    snapshot = find_request_for(verbatim_source) if verbatim_source else None
    if snapshot is None:
        snapshot = find_request_for(messages)
    if snapshot is None:
        CFG.LOGGER.warning(
            "Compaction waits a turn: no request recorded in this process sent "
            "this history."
        )
        return None
    mismatch = describe_fork_mismatch(snapshot, model)
    if mismatch is not None:
        CFG.LOGGER.warning(f"Compaction waits a turn: {mismatch}.")
        return None
    return snapshot


#: Sessions whose forced compaction is waiting for a request it can fork.
_deferred_compactions: set[str] = set()


def is_compaction_deferred(session: str) -> bool:
    """Whether *session* has a forced compaction waiting for its next fork."""
    return session in _deferred_compactions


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


def _configured_limits(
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


def _fork_or_defer(
    messages: "list[ModelMessage]",
    verbatim_source: "list[ModelMessage] | None",
    summarizer_agent: Any,
    session: str,
    force: bool,
) -> "tuple[RequestSnapshot | None, bool]":
    """The request to fork and whether to compact regardless of the limits.

    No request to fork defers the compaction; a forced one is remembered. With
    one, a forced compaction this session deferred earlier runs now.
    """
    fork = find_compaction_fork(
        messages, verbatim_source, getattr(summarizer_agent, "model", None)
    )
    if fork is None:
        _defer_compaction(session, force)
        return None, force
    return fork, _should_run_deferred_compaction(session) or force


def _defer_compaction(session: str, force: bool) -> None:
    """Remember a forced compaction that found nothing to fork, and say so."""
    if not force:
        return
    _deferred_compactions.add(session)
    zrb_print(
        stylize_warning(
            "  Nothing in this history was sent to the model in this process yet, "
            "so there is no request to summarize from. Compacting once your next "
            "message has sent it."
        ),
        plain=True,
    )


def _should_run_deferred_compaction(session: str) -> bool:
    """Whether *session* has a forced compaction waiting, clearing it."""
    if session not in _deferred_compactions:
        return False
    _deferred_compactions.discard(session)
    return True


def _record_compaction(
    spent: UsageTotals,
    session_name: "str | Callable[[], str | None] | None",
    messages: "list[ModelMessage]",
    started_at: float,
    compaction: "CompactionDetail | None" = None,
) -> None:
    """Write what this compaction cost, when it called the model at all.

    One line per compaction rather than one per call: the per-chunk calls are
    zrb's own way of fitting a history into a budget, and the question the line
    answers is what replacing that history cost. `record_totals` writes nothing
    for a compaction that never reached the model, which is the case for a
    history under the threshold and for one whose split left nothing to replace.

    A fire that reached no model is still a fire the caller logged at WARNING a
    moment earlier, so the silent case says so: otherwise the log claims a
    compaction happened and `/usage` shows none, with nothing explaining the
    difference.
    """
    record = record_totals(
        spent,
        session=_usage_session(session_name, messages),
        kind=KIND_SUMMARIZATION,
        duration_ms=get_elapsed_ms(started_at),
        compaction=compaction,
        component=COMPONENT_SUMMARIZER,
    )
    if record is None and compaction is not None:
        CFG.LOGGER.warning(
            "Compaction (%s) reached no model, so it has no usage line: %d "
            "messages were left as they were",
            compaction.reason,
            len(messages),
        )


def _usage_session(
    session_name: "str | Callable[[], str | None] | None",
    messages: "list[ModelMessage] | None",
) -> str:
    """The conversation a compaction's spend belongs to.

    Normally the run's own UI answers, which is what makes a delegated
    sub-agent's compaction land on the conversation that paid for it: its
    `BufferedUI` reports its parent's name. `/compress` runs before any run binds
    a UI and falls back to the name the caller passed.

    *session_name* cannot answer on its own, because it doubles as the verbatim
    archive's key: a delegation keys its archive per sub-agent on purpose, and
    the spend is still the parent conversation's.
    """
    ui = get_current_ui()
    name = getattr(ui, "conversation_session_name", "") if ui is not None else ""
    if name:
        return name
    # A caller can hand this function nothing to name the conversation by, and
    # accounting must not be the thing that raises into a turn.
    usable = messages if isinstance(messages, list) else []
    return _resolve_session_name(session_name, usable)


def _print_split(
    messages: "list[ModelMessage]",
    to_summarize: "list[ModelMessage]",
    to_keep: "list[ModelMessage]",
    limiter: "LLMLimiter",
) -> None:
    """The banner: what is replaced, what is read, and what is kept.

    The tail is kept verbatim and read by the summarizer as well, so the count
    read is named whenever a tail exists.
    """
    read_note = f", reading all {len(messages)}" if to_keep else ""
    zrb_print(
        stylize_warning(
            f"  Summarizing {len(to_summarize)} messages "
            f"({count_history_tokens(limiter, to_summarize)} tokens)"
            f"{read_note}; keeping {len(to_keep)} verbatim "
            f"({count_tail_tokens(limiter, to_keep)} tokens)."
        ),
        plain=True,
    )


def _warn_when_the_split_kept_nothing(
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
    Measured with the content counter directly, so a regression inside the tail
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


def _prepare_kept_tail(
    messages: "list[ModelMessage]",
    to_summarize: "list[ModelMessage]",
    to_keep: "list[ModelMessage]",
) -> "tuple[list[ModelMessage], list[ModelMessage], ModelMessage | None, list[ModelMessage]]":
    """Widen `to_keep` to cover a pending deferred call, then split what is
    left into the part rendered to text and the part kept structured.

    A still-unresolved tool call must survive compaction in native message
    form so pydantic-ai can resume it — never summarized away, regardless of
    what the token budget alone would have kept. This wins over
    `split_history`'s choice, not just over the pending call's own place
    within `to_keep`.

    Returns `(to_summarize, to_keep, verbatim_tail_message, structured_tail)`.
    """
    pending_idx_in_messages = pending_tail_start(messages)
    if pending_idx_in_messages is not None:
        keep_start = len(messages) - len(to_keep)
        if pending_idx_in_messages < keep_start:
            to_summarize = messages[:pending_idx_in_messages]
            to_keep = messages[pending_idx_in_messages:]
    pending_idx = pending_tail_start(to_keep)
    structured_tail = to_keep[pending_idx:] if pending_idx is not None else []
    verbatim_part = to_keep[:pending_idx] if pending_idx is not None else to_keep
    verbatim_tail_message = (
        _create_verbatim_tail_model_request(render_verbatim_messages(verbatim_part))
        if verbatim_part
        else None
    )
    return to_summarize, to_keep, verbatim_tail_message, structured_tail


def _without_archive_pointer(
    fitted: "_FittedSummary",
    messages: "list[ModelMessage]",
    to_keep: "list[ModelMessage]",
    verbatim_tail_message: "ModelMessage | None",
    structured_tail: "list[ModelMessage]",
    limiter: "LLMLimiter",
) -> "list[ModelMessage]":
    """The replacement the cap approved, minus the pointer to an unwritten archive.

    Dropping the pointer can only make the block smaller than the cap measured.
    """
    summary_message = _create_summary_model_request(
        _render_summary_content(fitted.model_text, fitted.carried_block, "")
    )
    return _assemble_summarized_history(
        summary_message,
        messages,
        to_keep,
        verbatim_tail_message,
        structured_tail,
        limiter,
    )
