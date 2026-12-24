"""History sanitization applied before every model call.

Several providers reject histories they produced a turn earlier (`content:
null`, missing `reasoning_content`, orphaned tool pairs). The failure
catalogue is in docs/technical-specs/llm-history-sanitization.md.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import is_dataclass, replace
from enum import IntEnum
from typing import TYPE_CHECKING

from zrb.config.config import CFG
from zrb.llm.contracts.config.limiter import (
    is_turn_start,
    remove_leading_output_returns,
)
from zrb.llm.contracts.shared.message import (
    EMPTY_CONTENT_PLACEHOLDER,
    TOOL_CALL_PLACEHOLDER,
    TOOL_RETURN_NULL_PLACEHOLDER,
    ensure_alternating_roles,
    sanitize_orphaned_tool_calls,
)
from zrb.llm.engine.agent.run.history_utils_problems import detect_history_problems
from zrb.llm.engine.agent.run.history_utils_text_only import (
    collapse_request_part,
    collapse_response_part,
)

if TYPE_CHECKING:
    from pydantic_ai import DeferredToolResults
    from pydantic_ai.messages import (
        ModelMessage,
        ModelRequest,
        ModelRequestPart,
        ModelResponse,
        ModelResponsePart,
    )


class TurnPruneFloor(IntEnum):
    """How many oldest turns `drop_oldest_turn` refuses to remove.

    `KEEP_DEFERRED_TURN` protects a turn holding an approved deferred tool
    call: dropping it would make the retry re-run a side-effecting tool.
    """

    ANY_TURN_MAY_DROP = 0
    KEEP_DEFERRED_TURN = 1


def drop_oldest_turn(
    history: list[ModelMessage],
    min_turns: "TurnPruneFloor | int" = TurnPruneFloor.ANY_TURN_MAY_DROP,
) -> list[ModelMessage]:
    """Remove the oldest turn, unless at most `min_turns` remain."""
    if not history:
        return history

    turn_count = 0
    for msg in history:
        if is_turn_start(msg):
            turn_count += 1

    if turn_count > 0 and turn_count <= min_turns:
        return history

    for i in range(1, len(history)):
        if is_turn_start(history[i]):
            return remove_leading_output_returns(history[i:])
    # No second turn: the oldest turn is the whole history, so dropping it
    # drops everything.
    return []


def strip_thinking_parts(messages: list[ModelMessage]) -> list[ModelMessage]:
    """Strip ThinkingParts from all ModelResponse messages.

    For providers that reject a stray `reasoning_content`; without
    ThinkingParts pydantic-ai sends none.
    """
    from pydantic_ai.messages import ModelResponse  # lazy: heavy third-party
    from pydantic_ai.messages import TextPart, ThinkingPart

    result: list[ModelMessage] = []
    for msg in messages:
        if not isinstance(msg, ModelResponse):
            result.append(msg)
            continue
        new_parts = [p for p in msg.parts if not isinstance(p, ThinkingPart)]
        if not new_parts:
            new_parts = [TextPart(content=TOOL_CALL_PLACEHOLDER)]
        elif not any(isinstance(p, TextPart) and p.content for p in new_parts):
            new_parts.insert(0, TextPart(content=TOOL_CALL_PLACEHOLDER))

        result.append(replace(msg, parts=new_parts))
    return result


def sanitize_history(
    messages: list[ModelMessage],
    allow_orphaned_tool_calls: bool = False,
) -> list[ModelMessage]:
    """Apply `_SANITIZE_STEPS` in order before a model call.

    `allow_orphaned_tool_calls=True` (set when resuming with
    `deferred_tool_results`) skips `sanitize_orphaned_tool_calls`. Violations
    before and after are logged at DEBUG only.
    """
    debug = CFG.LOGGER.isEnabledFor(logging.DEBUG)
    if debug:
        for p in detect_history_problems(messages):
            CFG.LOGGER.debug(f"sanitize_history [pre-fix]: {p}")

    for step in _SANITIZE_STEPS:
        if step is sanitize_orphaned_tool_calls and allow_orphaned_tool_calls:
            continue
        messages = step(messages)

    if debug:
        remaining = detect_history_problems(messages)
        if remaining:
            CFG.LOGGER.debug(
                "sanitize_history: problems remain after the pipeline — "
                f"step order or a step's contract may be wrong: {remaining}"
            )
    return messages


def filter_nil_content(messages: list[ModelMessage]) -> list[ModelMessage]:
    """Replace nil content with placeholders and drop nameless tool calls.

    - None/empty/whitespace content → "(empty)" (or "null" for ToolReturnPart)
    - ToolCallPart with no tool_name → dropped
    - ModelResponse with neither text nor tool calls → TextPart("(tool call)")

    Bedrock rejects blank text, OpenAI rejects null content. A tool-call-only
    response gets no placeholder: weaker models learn to echo it as output.
    """
    from pydantic_ai.messages import (  # lazy: heavy third-party
        ModelRequest,
        ModelResponse,
    )

    filtered: list[ModelMessage] = []
    for msg in messages:
        if not isinstance(msg, (ModelRequest, ModelResponse)):
            filtered.append(msg)
            continue
        valid_parts = _filter_message_parts(msg)
        if valid_parts:
            filtered.append(replace(msg, parts=valid_parts))
    return filtered


# Each step's output must be valid input for the next.
_SANITIZE_STEPS: tuple[Callable[[list[ModelMessage]], list[ModelMessage]], ...] = (
    filter_nil_content,
    sanitize_orphaned_tool_calls,
    ensure_alternating_roles,
)


def strip_to_text_only(history: list[ModelMessage]) -> list[ModelMessage]:
    """Sanitize history for last-resort retry.

    Collapses structured parts into plain text legal inside the parent
    message type (pydantic-ai's openai mapper asserts on a ``TextPart`` in a
    ``ModelRequest``). Tool parts become a ``(sanitized-history)`` prose label,
    not call syntax, so the model does not imitate it:

    ``ModelResponse`` (assistant role):
        ``ToolCallPart``          → ``TextPart("(sanitized-history) previously attempted to call tool …")``
        ``NativeToolCallPart``    → empty ``TextPart``: a provider-run call is not narrated, and the
                                    next ``sanitize_history`` pass turns the blank into ``"(empty)"``
        ``NativeToolReturnPart`` → ``TextPart("(sanitized-history) previous result from tool …")``
        ``ThinkingPart``          → ``TextPart(content)``
        ``TextPart``              → kept (empty content normalised to ``"(empty)"``)
    A ``ModelResponse`` left without any text part gets a leading
    ``TextPart("(tool call)")`` injected so providers still accept it.

    ``ModelRequest`` (user role):
        ``ToolReturnPart``                       → ``UserPromptPart("(sanitized-history) previous result …")``
        ``ToolReturnPart`` with ``outcome='retried'``
                                                 → ``UserPromptPart("(sanitized-history) prior retry feedback …")``
        ``UserPromptPart`` / ``SystemPromptPart``
                                                 → kept (empty content normalised to ``"(empty)"``)

    Both sides of every tool pair are converted, so nothing is orphaned.
    Large tool results are truncated.
    """
    from pydantic_ai.messages import ModelRequest  # lazy: heavy third-party
    from pydantic_ai.messages import ModelResponse, TextPart

    result: list[ModelMessage] = []
    for msg in history:
        if isinstance(msg, ModelRequest):
            parts = [collapse_request_part(p) for p in msg.parts]
            if parts:
                result.append(replace(msg, parts=parts))
        elif isinstance(msg, ModelResponse):
            parts = [collapse_response_part(p) for p in msg.parts]
            has_text = any(isinstance(p, TextPart) and p.content for p in parts)
            if not has_text:
                parts.insert(0, TextPart(content=TOOL_CALL_PLACEHOLDER))
            if parts:
                result.append(replace(msg, parts=parts))
        else:
            result.append(msg)

    if not result:
        return history
    return result


def merge_consecutive_messages(current_history, current_message):
    # lazy: heavy third-party
    from pydantic_ai.messages import ModelRequest, UserPromptPart

    if (
        current_history
        and isinstance(current_history[-1], ModelRequest)
        and current_message is not None
        and isinstance(current_message, (str, list))
    ):
        # A NEW ModelRequest: the last message is aliased to the history
        # manager's cached list, so appending in place would duplicate the
        # prompt on the next save.
        last_msg = current_history[-1]
        merged_parts = list(last_msg.parts) + [UserPromptPart(content=current_message)]
        current_history[-1] = replace(last_msg, parts=merged_parts)
        return None
    return current_message


# The "(tool call)" placeholder, and the "(tool call" weaker models echo.
_EMPTY_COMPLETION_MARKERS = frozenset(
    {TOOL_CALL_PLACEHOLDER, TOOL_CALL_PLACEHOLDER.rstrip(")")}
)


def is_empty_completion(result_output: object) -> bool:
    """True when a str output is blank or just the "(tool call)" placeholder."""
    if not isinstance(result_output, str):
        return False
    stripped = result_output.strip()
    return not stripped or stripped in _EMPTY_COMPLETION_MARKERS


def close_dangling_tool_calls(
    history: list[ModelMessage], reason: str
) -> list[ModelMessage]:
    """Synthesize a `ToolReturnPart` for every unresolved trailing `ToolCallPart`.

    An interrupted run leaves those calls dangling, which most providers
    reject. No-op unless the last message is a `ModelResponse` with tool calls.
    """
    # lazy: heavy third-party
    from pydantic_ai.messages import (
        ModelRequest,
        ModelResponse,
        ToolCallPart,
        ToolReturnPart,
    )

    if not history or not isinstance(history[-1], ModelResponse):
        return history
    tool_returns = [
        ToolReturnPart(
            tool_name=part.tool_name, content=reason, tool_call_id=part.tool_call_id
        )
        for part in history[-1].parts
        if isinstance(part, ToolCallPart)
    ]
    if not tool_returns:
        return history
    return [*history, ModelRequest(parts=tool_returns)]


def history_through_deferred_returns(
    messages: list[ModelMessage], results: DeferredToolResults
) -> list[ModelMessage] | None:
    """`messages` cut after its last `ModelRequest`, when it already holds a
    tool return for one of `results`' deferred calls.

    That is how far a resumed round got once pydantic-ai ran the approved
    tools, whatever failed after. `None` when the round never ran them.
    """
    from pydantic_ai.messages import ModelRequest  # lazy: heavy third-party

    # lazy: zrb internal (heavy via transitive)
    from zrb.llm.contracts.shared.message import is_tool_return_part

    deferred_ids = {*results.approvals, *results.calls}
    request_indexes = [
        i for i, msg in enumerate(messages) if isinstance(msg, ModelRequest)
    ]
    has_deferred_return = any(
        is_tool_return_part(part)
        and getattr(part, "tool_call_id", None) in deferred_ids
        for i in request_indexes
        for part in messages[i].parts
    )
    if not has_deferred_return:
        return None
    return list(messages[: request_indexes[-1] + 1])


def history_without_trailing_response(
    run_history: list[ModelMessage],
) -> list[ModelMessage]:
    """Drop the trailing assistant reply so an empty completion can be regenerated.

    A text turn ends on a `ModelResponse`; a structured voice turn ends on that
    response followed by its `final_result` acknowledgement request.
    """
    from pydantic_ai.messages import ModelRequest  # lazy: heavy third-party
    from pydantic_ai.messages import (
        ModelResponse,
        ToolReturnPart,
    )

    # lazy: zrb internal (heavy via transitive)
    from zrb.llm.contracts.util.spoken_reply import OUTPUT_TOOL_NAME

    if not run_history:
        return run_history
    if isinstance(run_history[-1], ModelResponse):
        trimmed = run_history[:-1]
        if trimmed:
            return trimmed
        return run_history
    if (
        len(run_history) >= 2
        and isinstance(run_history[-1], ModelRequest)
        and isinstance(run_history[-2], ModelResponse)
        and run_history[-1].parts
        and all(
            isinstance(part, ToolReturnPart)
            and getattr(part, "tool_name", None) == OUTPUT_TOOL_NAME
            for part in run_history[-1].parts
        )
    ):
        trimmed = run_history[:-2]
        if trimmed:
            return trimmed
    return run_history


def _filter_message_parts(
    msg: ModelRequest | ModelResponse,
) -> list[ModelRequestPart | ModelResponsePart]:
    from pydantic_ai.messages import (  # lazy: heavy third-party
        ModelResponse,
        TextPart,
        ToolCallPart,
    )

    valid_parts: list[ModelRequestPart | ModelResponsePart] = []
    has_text = False
    has_tool_call = False
    for part in msg.parts:
        if isinstance(part, ToolCallPart):
            if part.tool_name:
                valid_parts.append(part)
                has_tool_call = True
        else:
            valid_parts.append(_replace_nil_content(part))
            if isinstance(part, TextPart):
                has_text = True
    if (
        isinstance(msg, ModelResponse)
        and not has_text
        and not has_tool_call
        and valid_parts
    ):
        valid_parts.insert(0, TextPart(content=TOOL_CALL_PLACEHOLDER))
    return valid_parts


def _replace_nil_content(
    part: ModelRequestPart | ModelResponsePart,
) -> ModelRequestPart | ModelResponsePart:
    from pydantic_ai.messages import BaseToolReturnPart  # lazy: heavy third-party

    # NativeToolCallPart carries args, not content.
    if not is_dataclass(part) or not hasattr(part, "content"):
        return part
    content = getattr(part, "content", None)
    if content is None or (isinstance(content, str) and not content.strip()):
        placeholder = (
            TOOL_RETURN_NULL_PLACEHOLDER
            if isinstance(part, BaseToolReturnPart)
            else EMPTY_CONTENT_PLACEHOLDER
        )
        return replace(part, content=placeholder)
    return part
