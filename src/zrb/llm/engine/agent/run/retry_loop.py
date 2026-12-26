"""Stream-error retry decisions for `run_agent`.

- provider unreachable (DNS, refused, reset): backoff until `LLM_API_OUTAGE_WAIT`
- transient provider errors (429/5xx, a tool call the provider could not parse):
  backoff, capped count
- prompt-too-long: drop one history turn, capped count
- invalid tool call: inject one corrective message
- missing reasoning_content: strip thinking parts, once
- opaque 400: collapse history to text-only, once (provider-agnostic: text is
  what every provider accepts)
- stale deferred results: clear them, once
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from zrb.config.config import CFG
from zrb.llm.contracts.shared.turn_trace import trace_event
from zrb.llm.engine.agent.run.error_classifier import (
    brief_error_message,
    get_body_message,
    get_retry_wait,
    is_invalid_tool_call_error,
    is_missing_reasoning_content_error,
    is_prompt_too_long_error,
    is_provider_unreachable_error,
    is_retryable_error,
)
from zrb.llm.engine.agent.run.history_utils import (
    TurnPruneFloor,
    drop_oldest_turn,
    strip_thinking_parts,
    strip_to_text_only,
)

if TYPE_CHECKING:
    from pydantic_ai.messages import ModelMessage

    from zrb.llm.engine.agent.run.typing_aliases import PrintFn, PromptMessage


# The least an outage retry waits, so every one spends some of the outage clock.
_MIN_OUTAGE_WAIT_SECONDS = 1.0

_INVALID_TOOL_NAME_PATTERNS = (
    re.compile(
        r"unknown\s+(?:tool|function)(?:\s+name)?[:\s]+['\"`]?([A-Za-z_][A-Za-z0-9_]*)['\"`]?",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:tool|function)\s+['\"`]?([A-Za-z_][A-Za-z0-9_]*)['\"`]?\s+(?:not\s+(?:found|defined)|is\s+(?:not\s+)?invalid)",
        re.IGNORECASE,
    ),
)


@dataclass
class RetryState:
    """Counters and one-shot flags carried across stream-error retries."""

    context_retry_count: int = 0
    transient_retry_count: int = 0
    invalid_tool_retry_done: bool = False
    missing_reasoning_retry_done: bool = False
    opaque_retry_done: bool = False
    deferred_mismatch_retry_done: bool = False
    empty_completion_retry_count: int = 0
    max_context_retries: int = field(
        default_factory=lambda: CFG.LLM_MAX_CONTEXT_RETRIES
    )
    max_transient_retries: int = field(
        default_factory=lambda: max(0, CFG.LLM_API_MAX_RETRIES - 1)
    )
    max_empty_completion_retries: int = 2
    outage_retry_count: int = 0
    outage_waited_seconds: float = 0.0
    max_outage_wait: float = field(default_factory=lambda: CFG.LLM_API_OUTAGE_WAIT)


@dataclass
class RetryOutcome:
    """Decision returned by `handle_stream_error`."""

    should_retry: bool
    new_history: list[ModelMessage] | None = None
    new_message: PromptMessage = None
    clear_results: bool = False


async def handle_stream_error(
    state: RetryState,
    exc: Exception,
    current_history: list[ModelMessage],
    current_message: PromptMessage,
    run_history: list[ModelMessage],
    print_fn: PrintFn,
    min_turns: TurnPruneFloor = TurnPruneFloor.ANY_TURN_MAY_DROP,
) -> RetryOutcome:
    """Decide whether/how to retry after a stream error. Sleeps for transient errors.

    Each handler owns one error class and its budget on `state`, returning
    `None` to pass. Order matters: a transient status wins over a keyword guess.
    """
    if state.max_outage_wait > 0 and is_provider_unreachable_error(exc):
        # Exclusive: an outage spent past its clock is not then a transient.
        unreachable = await _retry_unreachable(
            state, exc, current_history, current_message, print_fn
        )
        _trace_retry("unreachable", exc, current_history, current_message, unreachable)
        return unreachable or RetryOutcome(should_retry=False)
    transient = await _retry_transient(
        state, exc, current_history, current_message, print_fn
    )
    if transient is not None:
        _trace_retry("transient", exc, current_history, current_message, transient)
        return transient
    for handler in (
        _retry_with_pruned_history,
        _retry_without_thinking_parts,
        _retry_with_tool_call_correction,
        _retry_with_text_only_history,
        _retry_without_stale_deferred_results,
    ):
        outcome = handler(
            state,
            exc,
            current_history,
            current_message,
            run_history,
            print_fn,
            min_turns,
        )
        if outcome is not None:
            _trace_retry(
                handler.__name__, exc, current_history, current_message, outcome
            )
            return outcome
    _trace_retry("none", exc, current_history, current_message, None)
    return RetryOutcome(should_retry=False)


def _trace_retry(
    strategy: str,
    exc: Exception,
    history_before: list[ModelMessage],
    message_before: PromptMessage,
    outcome: RetryOutcome | None,
) -> None:
    """Trace the strategy that answered a stream error, and what it did to the history.

    Names the error by its class and status, never its message: a provider's
    error text can echo the request.
    """
    trace_event(
        "retry",
        strategy=strategy.removeprefix("_retry_"),
        error=type(exc).__name__,
        status=getattr(exc, "status_code", None),
        will_retry=outcome is not None and outcome.should_retry,
        history_before=len(history_before),
        history_after=(
            len(outcome.new_history)
            if outcome is not None and outcome.new_history is not None
            else None
        ),
        message_changed=outcome is not None and outcome.new_message != message_before,
        results_cleared=outcome is not None and outcome.clear_results,
    )


async def _retry_unreachable(
    state: RetryState,
    exc: Exception,
    current_history: list[ModelMessage],
    current_message: PromptMessage,
    print_fn: PrintFn,
) -> RetryOutcome | None:
    """Back off and retry while the provider cannot be reached, up to the outage clock.

    The transient count is left alone: two quick retries suit a 502 from a
    provider having a bad moment, not a resolver that is down for minutes.
    """
    remaining = state.max_outage_wait - state.outage_waited_seconds
    if remaining <= 0:
        return None
    state.outage_retry_count += 1
    # Floored: a `Retry-After: 0` or `LLM_API_MAX_WAIT=0` would otherwise wait
    # nothing, spend nothing of the clock, and retry without end.
    wait_secs = min(
        max(
            _MIN_OUTAGE_WAIT_SECONDS,
            get_retry_wait(exc, state.outage_retry_count, CFG.LLM_API_MAX_WAIT),
        ),
        remaining,
    )
    state.outage_waited_seconds += wait_secs
    print_fn(
        f"\n[SYSTEM] Provider unreachable, retrying in {wait_secs:.0f}s"
        f" ({state.outage_waited_seconds:.0f}s of {state.max_outage_wait:.0f}s)..."
    )
    CFG.LOGGER.debug(
        f"Provider unreachable (attempt {state.outage_retry_count}): {exc}"
    )
    await asyncio.sleep(wait_secs)
    return RetryOutcome(
        should_retry=True, new_history=current_history, new_message=current_message
    )


async def _retry_transient(
    state: RetryState,
    exc: Exception,
    current_history: list[ModelMessage],
    current_message: PromptMessage,
    print_fn: PrintFn,
) -> RetryOutcome | None:
    """Back off and retry a 429/5xx, while the global transient budget lasts."""
    # An outage reaches here only with its own clock off, and is then transient.
    is_transient = is_retryable_error(exc) or is_provider_unreachable_error(exc)
    if not (is_transient and state.transient_retry_count < state.max_transient_retries):
        return None
    state.transient_retry_count += 1
    wait_secs = get_retry_wait(exc, state.transient_retry_count, CFG.LLM_API_MAX_WAIT)
    print_fn(
        f"\n[SYSTEM] Transient provider error ({brief_error_message(exc)}),"
        f" retrying in {wait_secs:.0f}s"
        f" (attempt {state.transient_retry_count}/{state.max_transient_retries})..."
    )
    CFG.LOGGER.debug(f"Retryable error (attempt {state.transient_retry_count}): {exc}")
    await asyncio.sleep(wait_secs)
    return RetryOutcome(
        should_retry=True, new_history=current_history, new_message=current_message
    )


def _retry_with_pruned_history(
    state: RetryState,
    exc: Exception,
    current_history: list[ModelMessage],
    current_message: PromptMessage,
    run_history: list[ModelMessage],
    print_fn: PrintFn,
    min_turns: TurnPruneFloor,
) -> RetryOutcome | None:
    """Drop the oldest turn and retry a context-length error.

    Passes when pruning cannot shrink the history: an identical retry fails
    the same way (and re-runs a pending approved tool), so the text-only
    collapse gets to truncate oversized tool results instead.
    """
    if not (
        is_prompt_too_long_error(exc)
        and state.context_retry_count < state.max_context_retries
    ):
        return None
    new_history = drop_oldest_turn(current_history, min_turns=min_turns)
    if len(new_history) >= len(current_history):
        return None
    state.context_retry_count += 1
    # transient_retry_count is not reset: it is a per-run cap.
    print_fn(
        f"\n[SYSTEM] Context too long, retrying with reduced history"
        f" (attempt {state.context_retry_count}/{state.max_context_retries})..."
    )
    CFG.LOGGER.debug(
        f"Prompt too long: retrying with {len(new_history)} history messages"
    )
    return RetryOutcome(
        should_retry=True, new_history=new_history, new_message=current_message
    )


def _retry_without_thinking_parts(
    state: RetryState,
    exc: Exception,
    current_history: list[ModelMessage],
    current_message: PromptMessage,
    run_history: list[ModelMessage],
    print_fn: PrintFn,
    min_turns: TurnPruneFloor,
) -> RetryOutcome | None:
    """Strip thinking parts for a provider that demands `reasoning_content`."""
    if not (
        is_missing_reasoning_content_error(exc)
        and not state.missing_reasoning_retry_done
    ):
        return None
    state.missing_reasoning_retry_done = True
    print_fn(
        "\n[SYSTEM] Provider requires reasoning_content in history — "
        "stripping thinking parts and retrying..."
    )
    CFG.LOGGER.debug(
        f"Missing reasoning_content error: {exc}. Stripping thinking parts from history."
    )
    return RetryOutcome(
        should_retry=True,
        new_history=strip_thinking_parts(current_history),
        new_message=current_message,
    )


def _retry_with_tool_call_correction(
    state: RetryState,
    exc: Exception,
    current_history: list[ModelMessage],
    current_message: PromptMessage,
    run_history: list[ModelMessage],
    print_fn: PrintFn,
    min_turns: TurnPruneFloor,
) -> RetryOutcome | None:
    """Tell the model its tool name does not exist, and how to call one properly."""
    # lazy: heavy third-party
    from pydantic_ai.messages import ModelRequest, UserPromptPart

    if not (is_invalid_tool_call_error(exc) and not state.invalid_tool_retry_done):
        return None
    state.invalid_tool_retry_done = True
    corrective = _create_tool_call_correction(
        _extract_invalid_tool_name(exc, current_history)
    )
    print_fn("\n[SYSTEM] Invalid tool call detected, asking model to retry...")
    CFG.LOGGER.debug(f"Invalid tool call error: {exc}. Injecting corrective message.")
    if isinstance(current_message, str):
        return RetryOutcome(
            should_retry=True,
            new_history=current_history,
            new_message=current_message + "\n\n" + corrective,
        )
    if isinstance(current_message, (list, tuple)):
        return RetryOutcome(
            should_retry=True,
            new_history=current_history,
            new_message=[*current_message, corrective],
        )
    return RetryOutcome(
        should_retry=True,
        new_history=list(run_history)
        + [ModelRequest(parts=[UserPromptPart(content=corrective)])],
        new_message=None,
    )


def _retry_with_text_only_history(
    state: RetryState,
    exc: Exception,
    current_history: list[ModelMessage],
    current_message: PromptMessage,
    run_history: list[ModelMessage],
    print_fn: PrintFn,
    min_turns: TurnPruneFloor,
) -> RetryOutcome | None:
    """Collapse history to text and retry once, for an unclassified 400.

    Typically a response that cannot round-trip through its own provider. An
    explainer tells the model the `(sanitized-history)` markers are a record,
    not a format to imitate. Pending deferred results are dropped: no tool
    call is left for them to answer.
    """
    # lazy: heavy third-party
    from pydantic_ai.messages import ModelRequest, UserPromptPart

    if state.opaque_retry_done or getattr(exc, "status_code", None) != 400:
        return None
    state.opaque_retry_done = True
    explainer = (
        "[SYSTEM] The conversation history above has been sanitized "
        "because your previous response could not round-trip through "
        "the current provider. Lines tagged `(sanitized-history)` are "
        "a TEXTUAL RECORD of past tool calls and results — they are "
        "NOT a tool-calling format and you must not imitate them. "
        "Continue the task using the normal tool-calling protocol: "
        "emit a real tool call when you need one, not a textual "
        "imitation."
    )
    sanitized = list(strip_to_text_only(current_history)) + [
        ModelRequest(parts=[UserPromptPart(content=explainer)])
    ]
    print_fn(
        "\n[SYSTEM] Model response rejected by provider — "
        "collapsing history to text-only and retrying..."
    )
    CFG.LOGGER.debug(f"Opaque 400 error: {exc}. Falling back to text-only history.")
    return RetryOutcome(
        should_retry=True,
        new_history=sanitized,
        new_message=current_message,
        clear_results=True,
    )


def _retry_without_stale_deferred_results(
    state: RetryState,
    exc: Exception,
    current_history: list[ModelMessage],
    current_message: PromptMessage,
    run_history: list[ModelMessage],
    print_fn: PrintFn,
    min_turns: TurnPruneFloor,
) -> RetryOutcome | None:
    """Clear pending tool results the summarizer orphaned, and retry.

    The summarizer removed the `ModelResponse` holding the deferred calls, so
    pydantic-ai raises `UserError`. `run_history` is returned rather than
    `None` because the next round sanitizes it unconditionally.
    """
    # lazy: heavy third-party
    from pydantic_ai.exceptions import UserError as PydanticUserError

    if state.deferred_mismatch_retry_done or not isinstance(exc, PydanticUserError):
        return None
    if not (
        "does not contain any unprocessed tool calls" in str(exc)
        or "does not contain a `ModelResponse`" in str(exc)
    ):
        return None
    state.deferred_mismatch_retry_done = True
    print_fn(
        "\n[SYSTEM] Deferred tool results reference stale history — "
        "clearing pending results and retrying..."
    )
    return RetryOutcome(should_retry=True, new_history=run_history, clear_results=True)


def _create_tool_call_correction(bad_name: str | None) -> str:
    if bad_name:
        lead = (
            "[SYSTEM] ⛔ STOP. Your last response is BROKEN.\n\n"
            f"You called: `{bad_name}` — this is NOT a real tool. "
            "It does not exist in the tool registry.\n"
        )
    else:
        lead = (
            "[SYSTEM] ⛔ STOP. Your last response is BROKEN — "
            "you called a tool name that does NOT exist.\n"
        )
    return lead + (
        "\nYou likely glued multiple tool names together (e.g., "
        "`ReadRead`, `ReadReadRead`, `ActivateSkillRead`, `EditEdit`) "
        "or invented/abbreviated a name. BOTH are INVALID. Concatenated "
        "names will ALWAYS be rejected. There is no `ReadRead` in any "
        "tool registry, anywhere.\n\n"
        "RULES — non-negotiable:\n"
        "- ONE tool call per response. ONE name. ONE JSON arguments object.\n"
        "- To do N actions, send N separate responses. Wait for each result.\n"
        "- Example: reading 3 files = 3 separate responses, ONE `Read` "
        "each, NEVER one response with `ReadReadRead`.\n"
        "- Tool names come from the available list — verbatim, "
        "case-sensitive. Do NOT invent, abbreviate, modify, or combine.\n\n"
        "Now: emit exactly ONE valid tool call. Pick the single most "
        "useful next action."
    )


def _extract_invalid_tool_name(
    exc: Exception, current_history: list[ModelMessage]
) -> str | None:
    """Return the bad tool name from the error body or recent history, else ``None``.

    History matters for Ollama-cloud, whose body is generic: ``SafeToolsetWrapper``
    writes ``Unknown tool name: 'X'`` into a tool return.

    The body is read through the classifier's shared extractor, so a nested
    Anthropic (``error.message``) or Bedrock (``Error.Message``) body keeps the
    tool name the provider sent instead of falling back to the generic prompt.
    """
    body_text = get_body_message(exc)
    if body_text:
        name = _match_invalid_tool_name(body_text)
        if name:
            return name
    for msg in reversed(current_history or []):
        for part in reversed(list(getattr(msg, "parts", None) or [])):
            content = getattr(part, "content", None)
            if not isinstance(content, str):
                continue
            name = _match_invalid_tool_name(content)
            if name:
                return name
    return None


def _match_invalid_tool_name(text: str) -> str | None:
    for pattern in _INVALID_TOOL_NAME_PATTERNS:
        match = pattern.search(text)
        if match:
            return match.group(1)
    return None
