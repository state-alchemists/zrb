"""How a compaction divides the history into what is replaced and what is kept."""

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from zrb.llm.contracts.shared.message import pending_tail_start
from zrb.llm.contracts.shared.message_text import render_verbatim_messages
from zrb.llm.engine.summarizer.history_summarizer.history_assembly import (
    create_verbatim_tail_model_request,
)

if TYPE_CHECKING:
    from zrb.llm.contracts.types import ModelMessage
else:
    ModelMessage = Any


@dataclass(frozen=True)
class CompactionSplit:
    """How a compaction divides the history.

    `to_summarize` is replaced by the summary; `to_keep` survives. Of the kept
    messages, `verbatim_tail_message` is their rendered text and
    `structured_tail` the trailing part that stays in native message form.
    """

    to_summarize: "list[ModelMessage]"
    to_keep: "list[ModelMessage]"
    verbatim_tail_message: "ModelMessage | None"
    structured_tail: "list[ModelMessage]"


def create_compaction_split(
    messages: "list[ModelMessage]",
    to_summarize: "list[ModelMessage]",
    to_keep: "list[ModelMessage]",
) -> "CompactionSplit":
    """Widen `to_keep` to cover a pending deferred call, then split what is
    left into the part rendered to text and the part kept structured.

    A still-unresolved tool call must survive compaction in native message
    form so pydantic-ai can resume it, whatever the token budget alone would
    have kept. This wins over `split_history`'s choice.
    """
    pending_in_messages = pending_tail_start(messages)
    if pending_in_messages is not None:
        keep_start = len(messages) - len(to_keep)
        if pending_in_messages < keep_start:
            to_summarize = messages[:pending_in_messages]
            to_keep = messages[pending_in_messages:]
    pending_in_kept = pending_tail_start(to_keep)
    structured_tail = to_keep[pending_in_kept:] if pending_in_kept is not None else []
    verbatim_part = (
        to_keep[:pending_in_kept] if pending_in_kept is not None else to_keep
    )
    verbatim_tail_message = (
        create_verbatim_tail_model_request(render_verbatim_messages(verbatim_part))
        if verbatim_part
        else None
    )
    return CompactionSplit(
        to_summarize, to_keep, verbatim_tail_message, structured_tail
    )
