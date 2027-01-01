"""The turn's opening prompt, its outbound history and its output shape."""

from __future__ import annotations

from dataclasses import is_dataclass, replace
from typing import TYPE_CHECKING, Any

from zrb.config.config import CFG
from zrb.llm.contracts.shared.ambient_state import current_reply_emotion
from zrb.llm.contracts.util.spoken_reply import (
    OUTPUT_TOOL_NAME,
    SpokenReply,
    describe_output_call,
    render_spoken_reply,
    reply_from_body,
    spoken_line_from_body,
)
from zrb.llm.engine.agent.run.history_utils import (
    is_empty_completion,
    merge_consecutive_messages,
)
from zrb.llm.engine.agent.run.structured_output import flatten_output_tool_calls
from zrb.llm.engine.agent.run.turn_cursor import TurnCursor

if TYPE_CHECKING:

    from pydantic_ai import Agent

    from zrb.llm.engine.agent.run.typing_aliases import History, PromptMessage

    # What a run hands back: the model's output (typed by the agent's own
    # `output_type`, so unknowable here) and the history it produced.
    AgentRunOutput = tuple[Any, History]


def restore_unflattened_history(
    messages: History,
    unflatten_prefix: tuple[History, int] | None,
) -> History:
    """Re-attach the unflattened prefix ahead of messages produced by a text run."""
    if unflatten_prefix is None or not isinstance(messages, list):
        return messages
    stored_prefix, flattened_len = unflatten_prefix
    return [*stored_prefix, *messages[flattened_len:]]


def apply_spoken_reply_output(cursor: TurnCursor, agent: "Agent[None, Any]") -> None:
    """Normalize structured or prose voice replies onto *cursor* and ambient emotion.

    Blank prose is left untouched so the outer loop's empty-completion retry handles it.
    """
    if isinstance(cursor.output, SpokenReply):
        reply = cursor.output
        cursor.output = render_spoken_reply(reply)
        cursor.answer = describe_output_call(reply.model_dump())
        cursor.spoken = reply.spoken.strip()
        cursor.emotion = reply.emotion
        current_reply_emotion.set(reply.emotion)
        return
    if not (
        isinstance(cursor.output, str)
        and cursor.output.strip()
        and _has_spoken_reply_output(agent)
    ):
        return
    reply = reply_from_body(cursor.output)
    cursor.output = render_spoken_reply(reply)
    spoken_line = spoken_line_from_body(reply.body)
    cursor.spoken = spoken_line or None
    cursor.emotion = ""
    cursor.spoken_from_body = True
    current_reply_emotion.set("")
    read = (
        f"its opening ({len(spoken_line)} characters) is read in place "
        "of a spoken line"
        if spoken_line
        else "no paragraph of it is prose, so the reply is read whole"
    )
    CFG.LOGGER.warning(
        f"A voice turn answered in prose; the reply is shown and {read}."
    )


def _output_type_members(agent: "Agent[None, Any]") -> tuple[object, ...]:
    """The concrete member types declared on *agent*'s `output_type`."""
    output_type = getattr(agent, "output_type", None)
    if output_type is None:
        return ()
    if isinstance(output_type, (list, tuple)):
        return tuple(output_type)
    members = getattr(output_type, "__args__", None)
    if isinstance(members, tuple):
        return members
    return (output_type,)


def _has_spoken_reply_output(agent: "Agent[None, Any]") -> bool:
    """Whether the turn may answer with `SpokenReply`, alone or beside text.

    A voice turn's output spec is `SpokenReply | str`, so a prose reply is a
    legal answer and not a rejected draft. A text turn's is `str` alone, where
    a string is simply the answer and nothing about it is a voice reply.
    """
    return any(member is SpokenReply for member in _output_type_members(agent))


def _is_text_only_output(agent: "Agent[None, Any]") -> bool:
    """Whether *agent* declares no structured output tool (`str`, alone or with
    `DeferredToolRequests`).

    When speech is switched off mid-session, or a delegated task inherits a
    parent's voice history, the next request does not offer `final_result` as a
    tool. Only an explicit text-only `output_type` answers True, so a mocked
    agent without a configured `output_type` is left untouched.
    """
    # lazy: heavy third-party
    from pydantic_ai import DeferredToolRequests

    members = _output_type_members(agent)
    return bool(members) and all(
        member in (str, DeferredToolRequests) for member in members
    )


def _prepare_send_history(
    agent: "Agent[None, Any]", history: History
) -> tuple[History, tuple[History, int] | None]:
    """Build the send-only history for *agent*, plus a restore handle if flattened.

    Keeping flattening send-only preserves stored `final_result` exchanges when
    speech is toggled off for a single turn and switched back on later.
    """
    if not _is_text_only_output(agent):
        return history, None
    flattened = flatten_output_tool_calls(history)
    if flattened == history:
        return history, None
    return flattened, (list(history), len(flattened))


def _prepare_opening_turn(
    agent: "Agent[None, Any]",
    history: History,
    prompt_content: PromptMessage,
) -> tuple[History, PromptMessage, History]:
    """Merge same-role prompts and return any prompt folded into `history[-1]`
    so `TurnCursor.accumulated` keeps it."""
    current_history = history
    tail_parts_before_merge = (
        len(getattr(current_history[-1], "parts", None) or ()) if current_history else 0
    )
    current_message = merge_consecutive_messages(current_history, prompt_content)
    merged_opening = _extract_merged_opening(
        current_history,
        tail_parts_before_merge,
        was_merged=(prompt_content is not None and current_message is None),
    )
    return current_history, current_message, merged_opening


_ROUND_TOOL_PART_KINDS = frozenset(
    {"tool-call", "tool-return", "builtin-tool-call", "builtin-tool-return"}
)


def _is_empty_turn_output(
    cursor: TurnCursor,
    *,
    after_block: bool = False,
    has_prior_answer: bool = False,
) -> bool:
    """Whether *cursor* produced a blank prose completion worth regenerating.

    A structured `final_result` call sets `cursor.answer`, so an explicit empty
    voice reply is accepted rather than retried as a blank provider completion.
    A continuation round after a blocking Stop hook that executed a tool call
    or follows an earlier non-empty answer is accepted too: a delta-only nudge
    asks the model to settle the gap and stop without repeating its reply.
    """
    if cursor.answer or not is_empty_completion(cursor.output):
        return False
    if after_block and (has_prior_answer or _has_round_tool_calls(cursor)):
        return False
    return True


def _has_round_tool_calls(cursor: TurnCursor) -> bool:
    """Whether the current round executed at least one non-output tool call."""
    for message in cursor.run_history[cursor.round_baseline :]:
        for part in getattr(message, "parts", None) or ():
            if (
                getattr(part, "part_kind", None) in _ROUND_TOOL_PART_KINDS
                and getattr(part, "tool_name", None) != OUTPUT_TOOL_NAME
            ):
                return True
    return False


def _extract_merged_opening(
    history: History,
    prior_tail_parts: int,
    *,
    was_merged: bool,
) -> History:
    """The turn's opening prompt when `merge_consecutive_messages` folded it into `history[-1]`.

    A voice turn ends with a `ModelRequest` carrying the `final_result`
    acknowledgement, so the next turn's `UserPromptPart` is appended to that
    request rather than placed in a new message. Seeding `TurnCursor.accumulated`
    with the appended part keeps Stop hooks (`finish-nudge`, `memory-reviewer`)
    seeing what the user asked on Turn 2 and beyond.
    """
    if not was_merged or not history:
        return []
    tail = history[-1]
    parts = getattr(tail, "parts", None)
    if (
        not isinstance(parts, (list, tuple))
        or len(parts) <= prior_tail_parts
        or not is_dataclass(tail)
    ):
        return []
    return [replace(tail, parts=list(parts[prior_tail_parts:]))]
