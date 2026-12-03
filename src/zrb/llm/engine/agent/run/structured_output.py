"""Turning a structured output's tool call back into a plain assistant answer.

pydantic-ai stores an `output_type` answer as a `final_result` tool call and its
return, not as text. The rest of zrb — the transcript, replay, the next request
and every Stop hook — reads the answer as a string, so a turn that produced a
`SpokenReply` is rewritten here before it reaches them.

A validation retry leaves an earlier invalid output call and its error return
before the accepted one. Every output call and return goes, so the record holds
the answer and the ordinary tool rounds, never a dead output exchange.
"""

from __future__ import annotations

import dataclasses
from typing import TYPE_CHECKING

from zrb.llm.contracts.util.spoken_reply import OUTPUT_TOOL_NAME

if TYPE_CHECKING:
    from zrb.llm.engine.agent.types import ModelMessage


def _is_output_part(part: object, tool_name: str) -> bool:
    """Whether *part* is the output tool's call or return."""
    # lazy: zrb internal (heavy via transitive)
    from zrb.llm.engine.agent.types import ToolCallPart, ToolReturnPart

    return (
        isinstance(part, (ToolCallPart, ToolReturnPart)) and part.tool_name == tool_name
    )


def _last_output_response_index(
    messages: list["ModelMessage"], tool_name: str
) -> int | None:
    """The index of the last response that carries the output call, or None."""
    # lazy: zrb internal (heavy via transitive)
    from zrb.llm.engine.agent.types import ModelResponse

    for index in range(len(messages) - 1, -1, -1):
        message = messages[index]
        if isinstance(message, ModelResponse) and any(
            _is_output_part(part, tool_name) for part in message.parts
        ):
            return index
    return None


def replace_output_tool_messages(
    messages: list["ModelMessage"],
    text: str,
    tool_name: str = OUTPUT_TOOL_NAME,
) -> list["ModelMessage"]:
    """*messages* with every output-tool call and return replaced by *text*.

    A history with no such call is returned unchanged, so a `DeferredToolRequests`
    answer or an ordinary text turn passes through. Validation retries leave an
    earlier invalid call and its error return before the accepted one, so every
    output call and return is removed, not only the last; the accepted call's
    response is the one that gets *text*. Earlier ordinary tool rounds are left
    alone, and a message left with no parts is dropped.
    """
    # lazy: zrb internal (heavy via transitive)
    from zrb.llm.engine.agent.types import ModelRequest, ModelResponse, TextPart

    output_index = _last_output_response_index(messages, tool_name)
    if output_index is None:
        return list(messages)

    normalized: list["ModelMessage"] = []
    for index, message in enumerate(messages):
        if not isinstance(message, (ModelRequest, ModelResponse)):
            normalized.append(message)
            continue
        kept = [part for part in message.parts if not _is_output_part(part, tool_name)]
        if index == output_index:
            kept.append(TextPart(text))
        if kept:
            normalized.append(dataclasses.replace(message, parts=kept))
        # A request left with no parts, or an invalid retry response that held
        # only the output call, is dropped.
    return normalized
