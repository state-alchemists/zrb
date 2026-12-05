"""The output tool's call in a run's history: dropping retries and flattening for text turns.

pydantic-ai stores an `output_type` answer as a `final_result` tool call and its
return. The record keeps that exchange as the model produced it: the call is
what the model wrote, and the screen, replay and the transcript render it.

A validation retry leaves an earlier output call behind, answered by a retry
prompt that asks the model again rather than by a tool return. That exchange is
not a tool pair a request can replay, so it is removed before the history is
stored. A subsequent text-only run does not declare `final_result` as a tool,
so stored output exchanges are flattened to rendered text before that request
goes out.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence
from typing import TYPE_CHECKING

from zrb.llm.contracts.shared.message import ensure_alternating_roles
from zrb.llm.contracts.util.spoken_reply import (
    OUTPUT_TOOL_NAME,
    describe_output_call,
    render_output_call,
)

if TYPE_CHECKING:
    from zrb.llm.engine.agent.types import ModelMessage


def drop_rejected_output_calls(
    messages: list["ModelMessage"],
    tool_name: str = OUTPUT_TOOL_NAME,
) -> list["ModelMessage"]:
    """*messages* without an output call that was asked for again.

    pydantic-ai answers an invalid output call with a tool return whose outcome
    is `retried` rather than an answer, and stores the accepted call beside a
    plain return. A call answered that way is not the reply, so it is removed
    together with the return that rejected it. A call with no return at all —
    the answer given as a retry prompt by an older provider — goes the same way.
    A rejected response that held only thinking beside the bad call is dropped
    whole so downstream sanitization does not invent a placeholder text part.

    A history whose output calls all hold an answer is returned unchanged, and
    a history with no output call passes through, so a text turn and a deferred
    answer are left alone.
    """
    # lazy: zrb internal (heavy via transitive)
    from zrb.llm.engine.agent.types import ModelRequest, ModelResponse

    rejected = _call_ids_without_answer(messages, tool_name)
    if not rejected:
        return list(messages)

    kept: list["ModelMessage"] = []
    for message in messages:
        if not isinstance(message, (ModelRequest, ModelResponse)):
            kept.append(message)
            continue
        parts = [
            part
            for part in message.parts
            if not (
                getattr(part, "tool_name", None) == tool_name
                and getattr(part, "tool_call_id", None) in rejected
            )
        ]
        if (
            isinstance(message, ModelResponse)
            and len(parts) < len(message.parts)
            and _is_thinking_only(parts)
        ):
            continue
        if parts:
            kept.append(dataclasses.replace(message, parts=parts))
        # A message left with no parts held only a rejected exchange.
    return kept


def flatten_output_tool_calls(
    messages: list["ModelMessage"],
    tool_name: str = OUTPUT_TOOL_NAME,
) -> list["ModelMessage"]:
    """Replace stored output-tool exchanges with rendered text for a text-only run.

    When speech is switched off mid-session, or a delegated task inherits a
    parent's voice history, the next request does not declare `final_result` as
    a tool. Replacing each stored output call with its rendered answer and
    dropping its acknowledgement return keeps providers that reject undeclared
    tool calls from failing, while leaving every ordinary tool exchange intact.
    """
    # lazy: zrb internal (heavy via transitive)
    from zrb.llm.engine.agent.types import (
        ModelRequest,
        ModelResponse,
        TextPart,
        ToolCallPart,
        ToolReturnPart,
    )

    if not _has_output_tool_parts(messages, tool_name):
        return list(messages)

    flattened: list["ModelMessage"] = []
    for message in messages:
        if isinstance(message, ModelResponse):
            parts, changed = _flatten_response_parts(
                message.parts, tool_name, ToolCallPart, TextPart
            )
            if changed and (not parts or _is_thinking_only(parts)):
                continue
            if parts:
                flattened.append(dataclasses.replace(message, parts=parts))
        elif isinstance(message, ModelRequest):
            parts = [
                part
                for part in message.parts
                if not (
                    isinstance(part, ToolReturnPart)
                    and getattr(part, "tool_name", None) == tool_name
                )
            ]
            if parts:
                flattened.append(dataclasses.replace(message, parts=parts))
        else:
            flattened.append(message)
    return ensure_alternating_roles(flattened)


def _flatten_response_parts(
    parts: Sequence[object],
    tool_name: str,
    tool_call_type: type,
    text_part_type: type,
) -> tuple[list[object], bool]:
    """Replace output tool calls in *parts* with rendered text parts."""
    kept: list[object] = []
    changed = False
    for part in parts:
        if (
            isinstance(part, tool_call_type)
            and getattr(part, "tool_name", None) == tool_name
        ):
            changed = True
            args = getattr(part, "args", None)
            rendered = render_output_call(args)
            if rendered is None:
                kept.append(text_part_type(describe_output_call(args, tool_name)))
            elif rendered:
                kept.append(text_part_type(rendered))
            continue
        kept.append(part)
    return kept, changed


def _has_output_tool_parts(messages: list["ModelMessage"], tool_name: str) -> bool:
    """Whether *messages* contains any call or return for *tool_name*."""
    # lazy: zrb internal (heavy via transitive)
    from zrb.llm.engine.agent.types import ToolCallPart, ToolReturnPart

    return any(
        isinstance(part, (ToolCallPart, ToolReturnPart))
        and getattr(part, "tool_name", None) == tool_name
        for message in messages
        for part in getattr(message, "parts", ())
    )


def _is_thinking_only(parts: Sequence[object]) -> bool:
    """Whether *parts* is non-empty and holds only thinking parts."""
    return bool(parts) and all(
        getattr(part, "part_kind", None) == "thinking" for part in parts
    )


def _call_ids_without_answer(
    messages: list["ModelMessage"], tool_name: str
) -> "set[str]":
    """The output calls in *messages* that no return answered."""
    # lazy: zrb internal (heavy via transitive)
    from zrb.llm.engine.agent.types import ToolCallPart, ToolReturnPart

    calls: set[str] = set()
    answered: set[str] = set()
    for message in messages:
        for part in getattr(message, "parts", []):
            if getattr(part, "tool_name", None) != tool_name:
                continue
            call_id = getattr(part, "tool_call_id", None)
            if call_id is None:
                continue
            if isinstance(part, ToolCallPart):
                calls.add(call_id)
            elif isinstance(part, ToolReturnPart):
                if getattr(part, "outcome", "success") != "retried":
                    answered.add(call_id)
    return calls - answered
