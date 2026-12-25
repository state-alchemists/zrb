"""What a compaction cost, written once it is over."""

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from zrb.config.config import CFG
from zrb.llm.contracts.config.limiter import get_run_llm_limiter
from zrb.llm.contracts.shared.agent_state import get_current_ui
from zrb.llm.contracts.shared.turn_trace import is_trace_enabled, trace_event
from zrb.llm.contracts.shared.usage_log import (
    COMPONENT_SUMMARIZER,
    KIND_SUMMARIZATION,
    CompactionDetail,
    UsageTotals,
    get_elapsed_ms,
    record_totals,
)
from zrb.llm.engine.summarizer.history_summarizer.history_assembly import (
    resolve_session_name,
)

if TYPE_CHECKING:
    from zrb.llm.contracts.config.limiter import LLMLimiter
    from zrb.llm.contracts.types import ModelMessage
else:
    ModelMessage = Any


def record_compaction_usage(
    spent: UsageTotals,
    session_name: "str | Callable[[], str | None] | None",
    messages: "list[ModelMessage]",
    started_at: float,
    compaction: "CompactionDetail | None" = None,
    result: "list[ModelMessage] | None" = None,
    limiter: "LLMLimiter | None" = None,
) -> None:
    """Write what this compaction cost, when it called the model at all.

    One line per compaction rather than one per call: the question the line
    answers is what replacing that history cost. `record_totals` writes nothing
    for a compaction that never reached the model.

    A fire that reached no model was still logged at WARNING a moment earlier,
    so the silent case says so: otherwise the log claims a compaction happened
    and `/usage` shows none, with nothing explaining the difference.

    *limiter* is the one the compaction counted with; the trace counts with it
    too, so its sizes agree with the rewrite. Without one, the run's own.
    """
    record = record_totals(
        spent,
        session=_resolve_usage_session(session_name, messages),
        kind=KIND_SUMMARIZATION,
        duration_ms=get_elapsed_ms(started_at),
        compaction=compaction,
        component=COMPONENT_SUMMARIZER,
    )
    _trace_compaction(spent, messages, started_at, compaction, result, limiter)
    if record is None and compaction is not None:
        CFG.LOGGER.warning(
            "Compaction (%s) reached no model, so it has no usage line: %d "
            "messages were left as they were",
            compaction.reason,
            len(messages),
        )


def _trace_compaction(
    spent: UsageTotals,
    messages: "list[ModelMessage]",
    started_at: float,
    compaction: "CompactionDetail | None",
    result: "list[ModelMessage] | None",
    limiter: "LLMLimiter | None",
) -> None:
    """Trace one compaction: why it fired and what it did to the history.

    *result* is the history it returned; the same list as *messages* means the
    history was left as it was. Tokens are counted only when the trace is on.
    """
    if not is_trace_enabled():
        return
    compacted = result is not None and result is not messages
    limiter = limiter or get_run_llm_limiter()
    trace_event(
        "compaction",
        reason=compaction.reason if compaction is not None else "unspecified",
        compacted=compacted,
        messages_before=len(messages),
        messages_after=len(result) if compacted and result is not None else None,
        tokens_before=limiter.count_tokens(messages),
        tokens_after=(
            limiter.count_tokens(result) if compacted and result is not None else None
        ),
        summarizer_requests=spent.requests,
        duration_ms=get_elapsed_ms(started_at),
    )


def _resolve_usage_session(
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
    # Accounting must not raise into a turn, even for a caller that passes
    # nothing to name the conversation by.
    usable = messages if isinstance(messages, list) else []
    return resolve_session_name(session_name, usable)
