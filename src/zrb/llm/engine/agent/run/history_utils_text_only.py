"""Part-level collapse behind `history_utils.strip_to_text_only`.

Each part becomes plain text legal inside its parent message type, so the
last-resort retry history round-trips through any provider.
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Any, TypeVar, cast

from zrb.llm.contracts.shared.message import EMPTY_CONTENT_PLACEHOLDER
from zrb.util.truncate import truncate_display

if TYPE_CHECKING:
    from pydantic_ai.messages import (
        BaseToolCallPart,
        BaseToolReturnPart,
        ModelRequestPart,
        ModelResponsePart,
        ThinkingPart,
    )

_TOOL_RESULT_MAX_CHARS = 500

# One message part, of either side: `_sanitize_content` hands back what it was given.
_PartT = TypeVar("_PartT")


def collapse_response_part(part: ModelResponsePart) -> ModelResponsePart:
    """Collapse one `ModelResponse` part to what the assistant role accepts."""
    from pydantic_ai.messages import (  # lazy: heavy third-party
        BaseToolCallPart,
        BaseToolReturnPart,
        TextPart,
        ThinkingPart,
    )

    if isinstance(part, BaseToolCallPart):
        return TextPart(content=_tool_call_to_text(part))
    if isinstance(part, BaseToolReturnPart):
        return TextPart(content=_tool_return_to_text(part))
    if isinstance(part, ThinkingPart):
        return TextPart(content=_thinking_part_content(part))
    return _sanitize_content(part)


def collapse_request_part(part: ModelRequestPart) -> ModelRequestPart:
    """Collapse one `ModelRequest` part to what the user role accepts."""
    from pydantic_ai.messages import (  # lazy: heavy third-party
        SystemPromptPart,
        ToolReturnPart,
        UserPromptPart,
    )

    if isinstance(part, ToolReturnPart):
        # Retry returns map to the user role without a tool_call_id.
        return UserPromptPart(content=_tool_return_to_text(part))
    if getattr(part, "part_kind", None) == "retry-prompt":
        # Match by kind string to flatten legacy retry parts without importing
        # the deprecated `RetryPromptPart` class.
        return UserPromptPart(content=_legacy_retry_to_text(part))
    if isinstance(part, (UserPromptPart, SystemPromptPart)):
        return _sanitize_content(part)
    return part


def _sanitize_content(part: _PartT) -> _PartT:
    """Replace empty or whitespace-only content with the empty placeholder."""
    if not hasattr(part, "content"):
        return part
    content = getattr(part, "content", None)
    if content is None or (isinstance(content, str) and not content.strip()):
        # `replace` is typed against the stdlib's `DataclassInstance` protocol,
        # which pydantic-ai's parts satisfy without declaring it.
        return replace(cast(Any, part), content=EMPTY_CONTENT_PLACEHOLDER)
    return part


def _tool_call_to_text(part: BaseToolCallPart) -> str:
    """Convert a ToolCallPart to a prose label (models imitated ``[Tool: name(args)]``)."""
    from pydantic_ai.messages import ToolCallPart  # lazy: heavy third-party

    if not isinstance(part, ToolCallPart):
        return ""
    name = part.tool_name or "(unnamed)"
    args = part.args if hasattr(part, "args") and part.args else ""
    return (
        f"(sanitized-history) previously attempted to call tool "
        f'"{name}" with arguments {args}. This text is a record, '
        "not a tool-calling format — do not imitate it."
    )


def _tool_return_to_text(part: BaseToolReturnPart) -> str:
    """Convert a BaseToolReturnPart to a truncated prose label.

    A retry is the same part with `outcome='retried'`, which is what pydantic-ai
    2.60 folded the deprecated `RetryPromptPart` into. It reads differently from
    a result — the model is being told why the call has to be made again — so the
    outcome decides the wording rather than the part type.
    """
    from pydantic_ai.messages import BaseToolReturnPart  # lazy: heavy third-party

    if not isinstance(part, BaseToolReturnPart):
        return ""
    name = part.tool_name if hasattr(part, "tool_name") else "(unnamed)"
    raw = part.content
    content = str(raw) if raw is not None else "(no value)"
    content = truncate_display(content, _TOOL_RESULT_MAX_CHARS)
    if getattr(part, "outcome", "success") == "retried":
        return f'(sanitized-history) prior retry feedback for tool "{name}": {content}'
    return f'(sanitized-history) previous result from tool "{name}": {content}'


def _legacy_retry_to_text(part: object) -> str:
    """A pre-2.60 `RetryPromptPart` as prose, read without importing the class."""
    name = getattr(part, "tool_name", None) or "(unnamed)"
    raw = getattr(part, "content", None)
    content = str(raw) if raw not in (None, "") else "(no value)"
    content = truncate_display(content, _TOOL_RESULT_MAX_CHARS)
    return f'(sanitized-history) prior retry feedback for tool "{name}": {content}'


def _thinking_part_content(part: ThinkingPart) -> str:
    """Extract the text content from a ThinkingPart."""
    from pydantic_ai.messages import ThinkingPart  # lazy: heavy third-party

    if not isinstance(part, ThinkingPart):
        return ""
    content = part.content if hasattr(part, "content") else ""
    return str(content) if content else EMPTY_CONTENT_PLACEHOLDER
