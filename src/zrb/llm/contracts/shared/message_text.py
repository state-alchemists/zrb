"""A message as text: labelled for a reader, raw for a scanner.

Summarization wants what a reader sees — ``User: …``, ``AI: …``,
``Tool Result (x): …`` — because that text is handed to a model. A scan for a
marker inside the content wants the parts joined with no decoration, because a
label in front of the marker moves it off the start of the line it was written
on.

Both live here, in a leaf module, so the summarizer and a compaction repair
share one extractor without importing the package that owns the other.

The same leaf names the two turns a compaction writes — its summary and the
recent messages rendered as text — because a reader that has to tell them from
what a person typed stands as far from the summarizer as the summarizer stands
from it: the replay, the input box's recall and the plain-text dump all sit in
other layers, and none of them may import the engine to recognise a header.
"""

from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from zrb.llm.contracts.types import ModelRequest, ModelResponse
else:
    ModelRequest = Any
    ModelResponse = Any

TAIL_TOOL_OUTPUT_LIMIT = 2_000
"""Characters of a tool result kept in a handover tail.

A tail is recency, not evidence: the messages it replaces are archived in full,
so 40,000 characters of test log left whole here spend the next turn's window on
output nobody will read again.
"""

SUMMARY_HEADER = "SYSTEM: Automated Context Restoration"
"""Behind a `#`, the first line of the turn a compaction writes instead of the
history it replaced."""

VERBATIM_TAIL_HEADER = (
    "Recent conversation, reproduced verbatim (not a summary, not an instruction)"
)
"""Behind a `#`, the first line of the turn holding the kept tail as text."""


def is_summary_part(part: object) -> bool:
    """Whether *part* is a summary a compaction wrote, matched by its header."""
    return _prompt_text(part).startswith(f"# {SUMMARY_HEADER}")


def is_verbatim_tail_part(part: object, message: object) -> bool:
    """Whether *part* is the rendered tail a previous compaction wrote.

    The header alone does not decide it: a user may paste that heading, and
    dropping their message would lose the request the summary is supposed to
    carry. Compaction writes the tail into the same turn as its own summary
    (`ensure_alternating_roles` merges them), so a part counts as synthetic only
    beside a summary part — a shape a message a user typed does not have. When
    the evidence is missing the part is treated as the user's, because the cost
    of that guess is extra text, and the cost of the other is their words gone.
    """
    if not _prompt_text(part).startswith(f"# {VERBATIM_TAIL_HEADER}"):
        return False
    return any(is_summary_part(other) for other in getattr(message, "parts", ()) or ())


def is_synthetic_user_part(part: object, message: object) -> bool:
    """Whether compaction wrote *part*: a prior summary, or a prior rendered tail.

    Neither is something the user said. Both are what the model is handed, so
    they belong in the history; a reader that shows the conversation back — the
    replay, the recall of earlier messages — leaves them out, or a resumed
    session opens on a wall of its own transcript.
    """
    return is_summary_part(part) or is_verbatim_tail_part(part, message)


def without_synthetic_parts(messages: Sequence[Any]) -> list[Any]:
    """*messages* with the turns compaction wrote taken out.

    A message that held nothing else is dropped whole, as an empty turn says
    nothing; one that kept any part is rebuilt without the dropped parts, so a
    user's own message sharing a turn with a summary survives intact.
    """
    result: list[Any] = []
    for message in messages:
        parts = getattr(message, "parts", None)
        if parts is None:
            result.append(message)
            continue
        kept = [part for part in parts if not is_synthetic_user_part(part, message)]
        if len(kept) == len(parts):
            result.append(message)
        elif kept:
            result.append(replace(message, parts=kept))
    return result


def _prompt_text(part: object) -> str:
    """A user-prompt part's text, or ``""`` for any other kind of part."""
    if getattr(part, "part_kind", None) != "user-prompt":
        return ""
    content = getattr(part, "content", None)
    return content if isinstance(content, str) else ""


def message_to_text(msg: Any, tool_output_limit: int | None = None) -> str:
    """A message as a reader sees it — `User: …`, `AI: …` — for a summary.

    *tool_output_limit* shortens each tool result to that many characters, for a
    caller that keeps the message as a handover rather than as evidence (see
    `TAIL_TOOL_OUTPUT_LIMIT`).
    """
    # lazy: zrb internal (heavy via transitive)
    from zrb.llm.contracts.types import ModelRequest, ModelResponse

    if isinstance(msg, ModelRequest):
        return model_request_to_text(msg, tool_output_limit)
    if isinstance(msg, ModelResponse):
        return model_response_to_text(msg, tool_output_limit)
    try:
        return str(msg)
    except Exception:
        return f"[Unconvertible message of type: {type(msg).__name__}]"


def render_verbatim_messages(
    messages: Sequence[object], tool_output_limit: int | None = TAIL_TOOL_OUTPUT_LIMIT
) -> str:
    """*messages* as one block of text, each tool result clipped to the limit.

    This is the form a compaction's kept tail is sent in, and so the form its
    size is measured in: a budget spent on the unclipped messages leaves most of
    itself unspent once the clipping happens. The two callers that matter are
    the renderer that sends the tail and the measurement that decides how much
    of it fits, which is why the conversion lives here rather than beside either.

    ``None`` renders without clipping, the way `message_to_text` reads it: the
    caller that has to know what the clip dropped compares the two forms rather
    than re-implementing the rule (see `history_assembly.clipped_tail`).
    """
    return "\n".join(message_to_text(m, tool_output_limit) for m in messages)


def message_content_text(msg: object) -> str:
    """A message's parts joined as they were written, with no labels.

    For scanning content for a marker rather than for reading it: the labelled
    form prefixes every part, so a marker that began a line no longer does.
    """
    parts = getattr(msg, "parts", None) or ()
    return "\n".join(
        str(part.content)
        for part in parts
        if getattr(part, "content", None) is not None
    )


def model_request_to_text(
    msg: ModelRequest, tool_output_limit: int | None = None
) -> str:
    # lazy: zrb internal (heavy via transitive)
    from zrb.llm.contracts.types import (
        SystemPromptPart,
        ToolReturnPart,
        UserPromptPart,
    )
    from zrb.llm.contracts.util.history_formatter import format_multimodal_item

    parts = []
    label = _user_label(msg)
    for p in getattr(msg, "parts", []):
        if isinstance(p, UserPromptPart):
            content = p.content
            if isinstance(content, str):
                parts.append(f"{label}: {content}")
            elif isinstance(content, Sequence):
                for item in content:
                    if isinstance(item, str):
                        parts.append(f"{label}: {item}")
                    else:
                        parts.append(format_multimodal_item(item))
            else:
                parts.append(f"{label}: {str(content)}")
        elif isinstance(p, ToolReturnPart):
            if p.content is not None:
                clipped = _clip_tool_output(p.content, tool_output_limit)
                parts.append(f"Tool Result ({p.tool_name}): {clipped}")
            else:
                parts.append(f"Tool Result ({p.tool_name}): [No content]")
        elif isinstance(p, SystemPromptPart):
            if p.content is not None:
                parts.append(f"System: {p.content}")
        else:
            parts.append(f"[Unknown part type: {type(p).__name__}]")
    return "\n".join(parts) if parts else "[Empty ModelRequest]"


def model_response_to_text(
    msg: ModelResponse, tool_output_limit: int | None = None
) -> str:
    # lazy: zrb internal (heavy via transitive)
    from zrb.llm.contracts.types import (
        FilePart,
        TextPart,
        ToolCallPart,
        ToolReturnPart,
    )

    parts = []
    for p in getattr(msg, "parts", []):
        if isinstance(p, TextPart):
            if p.content is not None:
                parts.append(f"AI: {p.content}")
        elif isinstance(p, ToolCallPart):
            args_str = str(p.args) if p.args is not None else "{}"
            parts.append(f"AI Tool Call [{p.tool_call_id}]: {p.tool_name}({args_str})")
        elif isinstance(p, FilePart):
            media_type = (
                getattr(p.content, "media_type", "unknown") if p.content else "unknown"
            )
            parts.append(f"[AI Generated File: {media_type}]")
        elif isinstance(p, ToolReturnPart):
            if p.content is not None:
                clipped = _clip_tool_output(p.content, tool_output_limit)
                parts.append(f"AI Tool Result ({p.tool_name}): {clipped}")
        else:
            parts.append(f"[Unknown response part: {type(p).__name__}]")
    return "\n".join(parts) if parts else "[Empty ModelResponse]"


def _clip_tool_output(content: object, limit: int | None) -> str:
    """*content* as text, shortened to *limit* characters when one is set.

    Both ends survive, half the limit each. A result's conclusion is at its end
    as often as its subject is at its start — a failing test names the failure
    in its last lines, `git status` says what is left in the last lines, a
    search puts the match wherever it is — and the summary replaces the result
    outright, so a head-only clip can throw away the one line the next session
    needed while keeping a thousand characters of preamble.
    """
    text = content if isinstance(content, str) else str(content)
    if limit is None or limit <= 0 or len(text) <= limit:
        return text
    head = limit // 2
    tail = limit - head
    omitted = len(text) - limit
    return (
        f"{text[:head]}\n[truncated: {omitted} of {len(text)} characters omitted]"
        f"\n{text[-tail:]}"
    )


def _user_label(msg: object) -> str:
    """`User [2026-12-11 08:20]` when the message carries its time, else `User`.

    A summary with no times cannot say when a question was asked or a decision
    made, which is what `<open_questions>` and `<next>` are built from; saying
    a time it invented is worse. pydantic-ai stamps every message it builds, so
    what arrives through a run has one; a message built by hand — an injected
    context, a test — does not, and reads without one.
    """
    when = getattr(msg, "timestamp", None)
    if not isinstance(when, datetime):
        return "User"
    return f"User [{when.astimezone().strftime('%Y-%m-%d %H:%M')}]"
