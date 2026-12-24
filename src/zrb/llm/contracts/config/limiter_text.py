"""Flatten message content into the string a token count is taken over."""

from typing import Any

ATTACHMENT_TOKEN_ESTIMATE = 1600
"""What one binary attachment (an image, after `scale_image_bytes`) is counted as:
roughly Anthropic's ~1.15-megapixel image. Its bytes are never counted as text,
which would spend the whole budget on one screenshot."""

# One token under tiktoken and four characters under the char/4 fallback, so
# both counters see ATTACHMENT_TOKEN_ESTIMATE tokens.
_ATTACHMENT_STAND_IN = " the" * ATTACHMENT_TOKEN_ESTIMATE


def flatten_content(content: object, skip_instructions: bool = False) -> str:
    """Flatten arbitrary message content into a string for token counting."""
    if isinstance(content, str):
        return content
    if isinstance(content, (int, float, bool)) or content is None:
        return str(content)
    # Collections are walked directly rather than via json.dumps/str(),
    # which are slow on large message lists.
    if isinstance(content, list):
        return _flatten_list(content, skip_instructions)
    if isinstance(content, dict):
        return _flatten_dict(content, skip_instructions)
    return _flatten_object(content, skip_instructions)


def _flatten_list(content: list[Any], skip_instructions: bool) -> str:
    """Flatten a list, appending only the newest `instructions` it carries.

    Pydantic AI sends the current instructions and does not replay
    historical ones, so counting every element's instructions would bill
    the caller for text the model never sees.
    """
    res = "".join(flatten_content(item, skip_instructions=True) for item in content)
    if skip_instructions:
        return res
    for item in reversed(content):
        instructions = getattr(item, "instructions", None)
        if instructions:
            return res + flatten_content(instructions, skip_instructions=True)
    return res


def _flatten_dict(content: dict[Any, Any], skip_instructions: bool) -> str:
    """Flatten a mapping as space-separated `key: value` pairs."""
    return " ".join(
        f"{flatten_content(key, skip_instructions=skip_instructions)}: "
        f"{flatten_content(value, skip_instructions=skip_instructions)}"
        for key, value in content.items()
    )


def _flatten_object(content: Any, skip_instructions: bool) -> str:
    """Flatten a message object by the content-bearing fields it exposes.

    Covers `ModelRequest`/`ModelResponse` (`parts`, `instructions`) and the
    part types (`content` on `UserPromptPart`/`TextPart`/`ToolReturnPart`/
    `SystemPromptPart`, `args` on `ToolCallPart`). `instructions` counts
    only when this object is the latest context, and only when set;
    the other three count whenever the attribute is present, so a field
    explicitly set to `None` still contributes.
    """
    if isinstance(getattr(content, "data", None), bytes):
        return _ATTACHMENT_STAND_IN  # `BinaryContent`
    fields = ["parts", "content", "args"]
    if not skip_instructions and getattr(content, "instructions", None):
        fields.insert(1, "instructions")
    res = ""
    for field in fields:
        if not hasattr(content, field):
            continue
        res += flatten_content(
            getattr(content, field),
            # `instructions` is already the newest by the time it is here.
            skip_instructions=(True if field == "instructions" else skip_instructions),
        )
    if res:
        return res
    try:
        return str(content)
    except Exception:
        return ""
