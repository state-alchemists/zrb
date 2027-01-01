"""How a fork's wire messages and response are adjusted for a side agent that holds fewer tools."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace

from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.tools import ToolDefinition

from zrb.config.config import CFG


def remind_unknown_tool_refusals(
    messages: list[ModelMessage], reminder: str
) -> list[ModelMessage]:
    """*messages* with *reminder* after every refusal of an unknown tool.

    Copies, never edits: the agent's own history keeps pydantic-ai's words.
    """
    if not reminder:
        return messages
    return [_remind_message(message, reminder) for message in messages]


def read_output_calls_as_text(
    response: ModelResponse,
    turn_output_tools: Sequence[ToolDefinition],
    own_output_tools: frozenset[str],
) -> ModelResponse:
    """*response* with calls to the turn's output tool read as the text they carry.

    Only a response made of such calls is rewritten: one that also calls a tool
    the side agent holds is a step toward an answer, and stays as it is. The
    text is the call's string arguments the tool's schema declares free-form,
    in schema order, so a tone enum (`emotion`) is not mistaken for words. A
    call carrying no text leaves the response alone, and the refusal that
    follows names what the side agent may call.
    """
    turn_names = {tool.name: tool for tool in turn_output_tools}
    calls = [part for part in response.parts if isinstance(part, ToolCallPart)]
    if not _is_only_unheld_output_calls(calls, turn_names, own_output_tools):
        return response
    pieces = (_read_text_arguments(call, turn_names[call.tool_name]) for call in calls)
    text = "\n\n".join(piece for piece in pieces if piece).strip()
    if not text:
        return response
    CFG.LOGGER.info(
        f"The fork called {calls[0].tool_name}, which it does not hold; "
        f"its {len(text)} characters are read as the text reply."
    )
    kept = [part for part in response.parts if not isinstance(part, ToolCallPart)]
    return replace(response, parts=[*kept, TextPart(content=text)])


def _remind_message(message: ModelMessage, reminder: str) -> ModelMessage:
    if not isinstance(message, ModelRequest):
        return message
    parts = [_remind_part(part, reminder) for part in message.parts]
    return replace(message, parts=parts)


def _remind_part(part: object, reminder: str) -> object:
    """*part* with *reminder* appended when it refuses an unknown tool.

    pydantic-ai answers such a call with a retried tool return whose cause is
    `unknown_tool`, before anything runs.
    """
    if (
        isinstance(part, ToolReturnPart)
        and part.retry is not None
        and part.retry.cause == "unknown_tool"
        and isinstance(part.content, str)
    ):
        return replace(part, content=f"{part.content} {reminder}")
    return part


def _is_only_unheld_output_calls(
    calls: Sequence[ToolCallPart],
    turn_names: dict[str, ToolDefinition],
    own_output_tools: frozenset[str],
) -> bool:
    """Whether *calls* is non-empty and every call is to an output tool the side
    agent does not hold."""
    return bool(calls) and all(
        call.tool_name in turn_names and call.tool_name not in own_output_tools
        for call in calls
    )


def _read_text_arguments(call: ToolCallPart, definition: ToolDefinition) -> str:
    """The free-form string arguments of *call*, in the order its schema lists them."""
    try:
        arguments = call.args_as_dict()
    except (ValueError, TypeError):
        return ""
    properties = definition.parameters_json_schema.get("properties", {})
    return "\n\n".join(
        value.strip()
        for name, spec in properties.items()
        if isinstance(spec, dict)
        and spec.get("type") == "string"
        and "enum" not in spec
        and isinstance(value := arguments.get(name), str)
        and value.strip()
    )
