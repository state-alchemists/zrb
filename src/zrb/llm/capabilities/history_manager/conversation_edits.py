"""Changing a conversation that is already stored.

`/save` keeps the live conversation under a new name, and `/rewind` drops the
messages a restored snapshot did not have. Both are one shape — read the stored
messages, write a different set back — and live here, beside the store and its
naming, so anything that holds a history manager can copy or truncate without
reaching up into another layer. Nothing here knows about a task, a session or a
UI.
"""

from __future__ import annotations

import dataclasses
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from zrb.llm.capabilities.history_manager.any_history_manager import (
        AnyHistoryManager,
    )
    from zrb.llm.engine.agent.types import ModelMessage


def copy_conversation(
    history_manager: "AnyHistoryManager", source: str, target: str
) -> None:
    """Store *source*'s messages under *target* too, leaving *source* in place.

    *target* is overwritten. What `/save` does with the running conversation.
    """
    history_manager.update(target, history_manager.load(source))
    history_manager.save(target)


def truncate_conversation(
    history_manager: "AnyHistoryManager", conversation_name: str, keep: int
) -> None:
    """Drop every message of *conversation_name* past the first *keep*.

    Never grows a conversation: a stored one already shorter than *keep* is
    left alone. When the last kept message is a voice turn's `final_result`
    acknowledgement that had the next turn's prompt merged onto it, that
    merged prompt is stripped so `/rewind` leaves no trace of the rewound turn.
    """
    messages = history_manager.load(conversation_name)
    if len(messages) < keep:
        return
    kept = list(messages[:keep])
    if kept:
        kept[-1] = _strip_merged_next_turn_prompt(kept[-1])
    if kept == messages:
        return
    history_manager.update(conversation_name, kept)
    history_manager.save(conversation_name)


def _strip_merged_next_turn_prompt(message: "ModelMessage") -> "ModelMessage":
    """Remove trailing user-prompt parts merged after an output-tool return."""
    parts = getattr(message, "parts", None)
    if not isinstance(parts, (list, tuple)) or not dataclasses.is_dataclass(message):
        return message
    # lazy: zrb internal (heavy via transitive)
    from zrb.llm.contracts.util.spoken_reply import OUTPUT_TOOL_NAME

    last_output_return = -1
    for index, part in enumerate(parts):
        if (
            getattr(part, "part_kind", None) == "tool-return"
            and getattr(part, "tool_name", None) == OUTPUT_TOOL_NAME
        ):
            last_output_return = index
    if last_output_return < 0 or last_output_return == len(parts) - 1:
        return message
    trailing = parts[last_output_return + 1 :]
    if not all(getattr(part, "part_kind", None) == "user-prompt" for part in trailing):
        return message
    return dataclasses.replace(message, parts=list(parts[: last_output_return + 1]))
