"""Turning a structured output's tool call back into a plain assistant answer.

pydantic-ai stores an `output_type` answer as a `final_result` tool call and its
return, not as text. The rest of zrb — the transcript, replay, the next request
and every Stop hook — reads the answer as a string, so a turn that produced a
`SpokenReply` is rewritten here before it reaches them.

Only the final output call is touched. Tool calls the turn made on the way to
the answer keep their calls and returns, because that is what the model needs
to see again: the work it did, then a text answer.
"""

from __future__ import annotations

import dataclasses
from typing import TYPE_CHECKING

from zrb.llm.contracts.util.spoken_reply import OUTPUT_TOOL_NAME

if TYPE_CHECKING:
    from zrb.llm.engine.agent.types import ModelMessage


def replace_output_tool_messages(
    messages: list["ModelMessage"],
    text: str,
    tool_name: str = OUTPUT_TOOL_NAME,
) -> list["ModelMessage"]:
    """*messages* with the `tool_name` call and return replaced by *text*.

    A history with no such call is returned unchanged, so a `DeferredToolRequests`
    answer or an ordinary text turn passes through. The call is replaced in the
    last response that carries it, and the return that answers that call is
    removed wherever it sits — a provider may put another message after it;
    earlier tool rounds are left alone.
    """
    # lazy: zrb internal (heavy via transitive)
    from zrb.llm.engine.agent.types import (
        ModelRequest,
        ModelResponse,
        TextPart,
        ToolCallPart,
        ToolReturnPart,
    )

    normalized = list(messages)
    output_call_id: str | None = None
    for index in range(len(normalized) - 1, -1, -1):
        message = normalized[index]
        if not isinstance(message, ModelResponse):
            continue
        kept = []
        for part in message.parts:
            if isinstance(part, ToolCallPart) and part.tool_name == tool_name:
                output_call_id = part.tool_call_id
                continue
            kept.append(part)
        if len(kept) == len(message.parts):
            continue
        normalized[index] = dataclasses.replace(message, parts=[*kept, TextPart(text)])
        break
    if output_call_id is None:
        return normalized

    def is_output_return(part: object) -> bool:
        return (
            isinstance(part, ToolReturnPart)
            and part.tool_name == tool_name
            and (part.tool_call_id == output_call_id or not part.tool_call_id)
        )

    filtered: list["ModelMessage"] = []
    for message in normalized:
        if not isinstance(message, ModelRequest):
            filtered.append(message)
            continue
        kept = [part for part in message.parts if not is_output_return(part)]
        if len(kept) == len(message.parts):
            filtered.append(message)
        elif kept:
            filtered.append(dataclasses.replace(message, parts=kept))
        # An empty request is dropped, not left as a message with no parts.
    return filtered
