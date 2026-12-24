"""Invariant violations a provider enforces and pydantic-ai does not check.

Reported at DEBUG by `history_utils.sanitize_history`; nothing here changes a
history.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from zrb.llm.contracts.shared.message import validate_tool_pair_integrity

if TYPE_CHECKING:
    from pydantic_ai.messages import ModelMessage


def detect_history_problems(messages: list[ModelMessage]) -> list[str]:
    """Invariant violations providers enforce but pydantic-ai does not check."""
    from pydantic_ai.messages import ModelResponse  # lazy: heavy third-party
    from pydantic_ai.messages import TextPart, ToolCallPart

    problems: list[str] = []
    prev_type: type | None = None

    for i, msg in enumerate(messages):
        problems.extend(
            _detect_message_problems(
                i, msg, prev_type, ModelResponse, TextPart, ToolCallPart
            )
        )
        prev_type = type(msg)

    _, pair_problems = validate_tool_pair_integrity(messages)
    problems.extend(pair_problems)
    return problems


def _detect_message_problems(
    index: int,
    msg: ModelMessage,
    prev_type: type | None,
    model_response_cls: type,
    text_part_cls: type,
    tool_call_part_cls: type,
) -> list[str]:
    problems: list[str] = []
    parts = getattr(msg, "parts", None)
    if not parts:
        return [f"msg[{index}] ({type(msg).__name__}) has no parts"]

    for j, part in enumerate(parts):
        content = getattr(part, "content", "N/A")
        if content is None or content == "":
            problems.append(
                f"msg[{index}].parts[{j}] ({type(part).__name__}) has nil/empty content"
            )

    if isinstance(msg, model_response_cls):
        has_text = any(isinstance(p, text_part_cls) and p.content for p in parts)
        has_tool = any(isinstance(p, tool_call_part_cls) for p in parts)
        if not has_text and not has_tool:
            problems.append(f"msg[{index}] ModelResponse has no text and no tool calls")

    if prev_type is not None and type(msg) is prev_type:
        problems.append(
            f"msg[{index}] and msg[{index - 1}] are consecutive {type(msg).__name__}"
        )
    return problems
