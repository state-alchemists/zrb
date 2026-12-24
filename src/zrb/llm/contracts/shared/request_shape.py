"""What a recorded request looked like, as part kinds and lengths and never text."""

from collections.abc import Sequence

from pydantic_ai.messages import ModelMessage
from pydantic_ai.models import ModelRequestParameters

MessageShapes = tuple[tuple[tuple[str, int], ...], ...]


def message_shapes(messages: Sequence[ModelMessage]) -> MessageShapes:
    """Each message's parts and their content lengths, never their text."""
    return tuple(
        tuple(
            (str(getattr(part, "part_kind", "?")), _content_length(part))
            for part in message.parts
        )
        for message in messages
    )


def instructions_shape(parameters: ModelRequestParameters) -> str:
    """The instructions' size, as the parts and characters the provider prices."""
    parts = parameters.instruction_parts or ()
    chars = sum(max(0, _content_length(part)) for part in parts)
    return f"{len(parts)} part(s) of {chars} chars"


def describe_shape_change(
    recorded: MessageShapes, messages: Sequence[ModelMessage]
) -> str:
    """Where *messages* changed since *recorded* was taken, for the log."""
    if not recorded:
        return "; the recorded shape was not kept"
    current = message_shapes(messages)
    if current == recorded:
        return "; the recorded request is unchanged"
    for index, (was, now) in enumerate(zip(recorded, current)):
        if was != now:
            return (
                f"; the recorded request changed at message {index}: "
                f"{_shape_text(was)} became {_shape_text(now)}"
            )
    return (
        f"; the recorded request changed from {len(recorded)} messages "
        f"to {len(current)}"
    )


def _content_length(part: object) -> int:
    """How many characters a part's content holds, or -1 when it is not text."""
    content = getattr(part, "content", None)
    return len(content) if isinstance(content, str) else -1


def _shape_text(shape: tuple[tuple[str, int], ...]) -> str:
    """A message's shape as one readable token, for the log line."""
    parts = (kind if length < 0 else f"{kind}:{length}" for kind, length in shape)
    return "[" + ", ".join(parts) + "]"
