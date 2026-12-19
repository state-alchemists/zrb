"""Utility for formatting pydantic-ai conversation history into human-readable text."""

import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING

from zrb.config.config import CFG
from zrb.llm.contracts.util.live_context_block import split_live_context
from zrb.llm.contracts.util.tool_args import (
    is_empty_tool_args,
    parse_tool_args_value,
    truncate_tool_args_values,
)
from zrb.util.truncate import truncate_display, truncate_head_tail

if TYPE_CHECKING:
    from zrb.llm.contracts.types import ModelMessage

_OUTCOME_ICONS = {"success": "✅", "retried": "🔄"}


def outcome_icon(outcome: object) -> str:
    """The icon for a tool outcome, shared so the transcript and its replay agree.

    A retried call did not fail — the model was asked to make it again — so it
    must not read as an error in either place. Anything unrecognized does.
    """
    return _OUTCOME_ICONS.get(str(outcome), "❌")


def extract_last_response_text(messages: "Sequence[ModelMessage]") -> str:
    """Return the text of the most recent assistant response with any answer,
    or ``""``. Recovers the last response for export after a session load,
    rendering a stored `final_result` voice call the way the screen does."""
    # lazy: zrb internal (heavy via transitive)
    from zrb.llm.contracts.util.spoken_reply import OUTPUT_TOOL_NAME, render_output_call

    for msg in reversed(messages):
        if getattr(msg, "kind", None) != "response":
            continue
        texts: list[str] = []
        for part in getattr(msg, "parts", []):
            pkind = getattr(part, "part_kind", None)
            if pkind == "text":
                content = str(getattr(part, "content", ""))
                if content:
                    texts.append(content)
            elif (
                pkind == "tool-call"
                and getattr(part, "tool_name", None) == OUTPUT_TOOL_NAME
            ):
                rendered = render_output_call(getattr(part, "args", None))
                if rendered:
                    texts.append(rendered)
        text = "\n".join(texts)
        if text.strip():
            return text
    return ""


def extract_user_message_texts(messages: "Sequence[ModelMessage]") -> list[str]:
    """Return the user-prompt texts of *messages*, newest first.

    Feeds Up-arrow recall for a loaded conversation; only ``user-prompt``
    parts count.
    """
    texts: list[str] = []
    for msg in messages:
        if getattr(msg, "kind", None) != "request":
            continue
        for part in getattr(msg, "parts", []) or []:
            if getattr(part, "part_kind", None) != "user-prompt":
                continue
            content = getattr(part, "content", "") or ""
            content = _strip_live_context(content)
            text = _render_user_content(content, full=True)
            if text.strip():
                texts.append(text)
    texts.reverse()
    return texts


@dataclass(frozen=True)
class TranscriptPolicy:
    """How each part of a transcript is cut, for a reader that will act on it.

    The default render is a width for a person reading — 200 characters of a
    tool return, three of its lines, ten of thinking. An agent whose job is to
    state a number cannot work from that, and one that states a wrong number
    writes it where it will be read again. So the transcript is rendered whole
    (``full=True``) and the one part that dominates it is capped: the tool
    returns, at both ends and with the gap named.

    Only a return that succeeded is capped. A failed or retried call's text is
    what the agent has to reason about, and it is short by nature.
    """

    tool_return_head_chars: int | None = None
    tool_return_tail_chars: int = 0
    tool_return_keep: frozenset[str] = frozenset()
    include_thinking: bool = True
    #: Characters one tool call's rendered arguments are cut to, both ends kept.
    #: `0` keeps every argument whole. Returns carry most of a transcript's
    #: characters, but a `Write` or a board write carries the whole deliverable
    #: in its arguments, so a reader handed capped returns and whole arguments
    #: still pays for the largest thing the turn produced.
    tool_call_args_chars: int = 0
    #: Tool names whose arguments are never cut, whatever `tool_call_args_chars`
    #: says. A call can carry the message itself rather than an instruction —
    #: the assistant's reply holds what it told the user — and a reader given the
    #: front and the back of a sentence records the half it read as the whole.
    tool_call_args_keep: frozenset[str] = frozenset()

    def tool_return_cap(
        self, tool_name: str | None, outcome: str
    ) -> tuple[int, int] | None:
        """The ``(head, tail)`` this return is cut to, or ``None`` for whole."""
        if self.tool_return_head_chars is None:
            return None
        if tool_name in self.tool_return_keep or outcome != "success":
            return None
        return self.tool_return_head_chars, self.tool_return_tail_chars

    def tool_call_args_cap(
        self, tool_name: str | None = None
    ) -> tuple[int, int] | None:
        """The ``(head, tail)`` one call's arguments are cut to, or ``None``.

        Both ends are kept for a return's reason and one of its own: the path,
        the pattern and the command are at the front, while the content of a
        `Write` is read from its end as often as from its start. A tool in
        `tool_call_args_keep` carries a message rather than an instruction, and
        its arguments arrive whole.
        """
        if self.tool_call_args_chars <= 0:
            return None
        if tool_name in self.tool_call_args_keep:
            return None
        # Three fifths at the front, the same shape as the return caps' 1,200/800.
        head = self.tool_call_args_chars * 3 // 5
        return head, self.tool_call_args_chars - head


def format_history_as_text(
    messages: "Sequence[ModelMessage]",
    max_length: int | None = None,
    *,
    full: bool = False,
    policy: TranscriptPolicy | None = None,
) -> str:
    """Format pydantic-ai conversation history as human-readable text.

    Mimics the streaming style:
    - User messages: 💬 {time} >> {content}
    - Assistant text: 🤖 {time} >> {content}
    - Tool calls: 🧰 {tool_call_id} | {tool_name} {args}
    - Tool returns: 🔠 {tool_call_id} | Return {content}

    Args:
        messages: List of ModelMessage (ModelRequest or ModelResponse)
        max_length: Maximum length of output text (truncated if exceeded).
                    Defaults to CFG.LLM_HISTORY_MAX_DISPLAY_CHARS. Ignored
                    when ``full`` is True.
        full: When True, apply no truncation at all (for export).
        policy: How each part is cut within ``full`` — the shape a reader that
                acts on the text needs rather than a human reading a screen.
                Without one, ``full`` renders every part entire.
    """
    if max_length is None:
        max_length = CFG.LLM_HISTORY_MAX_DISPLAY_CHARS
    if not messages:
        return "📭 Empty conversation history."

    lines = []
    pending_tool_calls: dict[str, str] = {}

    for msg in messages:
        kind = getattr(msg, "kind", "unknown")

        if kind == "request":
            lines.extend(_format_request(msg, pending_tool_calls, full, policy))
        elif kind == "response":
            lines.extend(_format_response(msg, pending_tool_calls, full, policy))

    result = "\n".join(lines)
    if not full and len(result) > max_length:
        truncate_msg = (
            f"\n... (truncated, showing {max_length} of {len(result)} characters)"
        )
        result = result[:max_length] + truncate_msg

    return result


def render_user_prompt_content(content) -> str:
    """A user prompt's ``content`` as the one text a transcript shows.

    A multimodal prompt is a sequence of text items interleaved with image,
    audio, video and document attachments. The text is kept as it was typed, and
    each attachment becomes a placeholder naming its media type: a reader needs
    to know an image was attached, never what its bytes are. ``str()`` on the
    sequence would write the attachment's bytes into the transcript.
    """
    if isinstance(content, str):
        return content
    if content is None:
        return ""
    if isinstance(content, (bytes, bytearray)):
        return "[Binary Content]"
    if isinstance(content, Sequence):
        return "\n\n".join(format_multimodal_item(item) for item in content)
    return str(content)


def format_multimodal_item(item) -> str:
    """Render one item of a multimodal ``UserPromptPart.content`` sequence.

    Shared with ``llm/engine/summarizer/message_converter.py``.
    """
    if isinstance(item, str):
        return item
    # lazy: zrb internal (heavy via transitive)
    from zrb.llm.contracts.types import (
        AudioUrl,
        BinaryContent,
        DocumentUrl,
        ImageUrl,
        VideoUrl,
    )

    if isinstance(item, ImageUrl):
        return f"[Image URL: {item.url}]"
    if isinstance(item, AudioUrl):
        return f"[Audio URL: {item.url}]"
    if isinstance(item, VideoUrl):
        return f"[Video URL: {item.url}]"
    if isinstance(item, DocumentUrl):
        return f"[Document URL: {item.url}]"
    if isinstance(item, BinaryContent):
        media_type = getattr(item, "media_type", "unknown")
        return f"[Binary Content: {media_type}]"
    return f"[Unknown User Content: {type(item).__name__}]"


def indent_lines(text: str, indent: int = 2, max_lines: int | None = 50) -> list[str]:
    """Indent each line of *text*, keeping at most *max_lines* (None: all)."""
    indent_str = " " * indent
    lines = []
    text_lines = text.split("\n")

    limit = len(text_lines) if max_lines is None else max_lines
    for line in text_lines[:limit]:
        lines.append(f"{indent_str}{line}")

    if max_lines is not None and len(text_lines) > max_lines:
        remaining = len(text_lines) - max_lines
        lines.append(f"{indent_str}... ({remaining} more lines)")

    return lines


def truncate(text: str, max_length: int | None = None) -> str:
    """Truncate text to max_length with ellipsis."""
    if max_length is None:
        max_length = CFG.LLM_HISTORY_TRUNCATE_LENGTH
    return truncate_display(text, max_length)


def format_args(
    args,
    full: bool = False,
    policy: TranscriptPolicy | None = None,
    tool_name: str | None = None,
) -> str:
    """Format tool call arguments for display; ``full`` skips truncation.

    A policy adds one cap on the rendered text, and only to a ``full`` render: a
    preview cut to 50 characters was never the cost this is for. *tool_name* is
    what the policy reads to tell a call whose arguments are a message from one
    whose arguments are an instruction.
    """
    text = _format_args_whole(args, full)
    cap = policy.tool_call_args_cap(tool_name) if policy is not None and full else None
    if cap is None:
        return text
    return truncate_head_tail(text, *cap)


def format_timestamp(timestamp) -> str:
    """Format a datetime or ISO string as ``HH:MM``, or ``""``."""
    if timestamp is None:
        return ""

    try:
        if isinstance(timestamp, str):
            if timestamp.endswith("Z"):
                timestamp = timestamp[:-1] + "+00:00"
            dt = datetime.fromisoformat(timestamp)
        elif isinstance(timestamp, datetime):
            dt = timestamp
        else:
            return ""

        return dt.strftime("%H:%M")
    except (ValueError, TypeError):
        return ""


def _strip_live_context(content):
    """Strip a trailing ``<live-context>`` block off a user-prompt content value.

    History persists the block inline (a string suffix, or a trailing string
    item of a multimodal prompt); recall must not show it as typed text.
    """
    if isinstance(content, str):
        return split_live_context(content)[0]
    if isinstance(content, Sequence):
        items = list(content)
        if items and isinstance(items[-1], str):
            message, live_context = split_live_context(items[-1])
            if live_context is not None:
                if message.strip():
                    items[-1] = message
                else:
                    items.pop()
        return items
    return content


def _format_request(
    msg,
    pending_tool_calls: dict[str, str],
    full: bool = False,
    policy: TranscriptPolicy | None = None,
) -> list[str]:
    """Format a ModelRequest message; tool returns render first."""
    lines: list[str] = []
    timestamp = format_timestamp(getattr(msg, "timestamp", None))
    grouped = _group_request_parts(getattr(msg, "parts", []))

    for part in grouped["tool_return"]:
        lines.extend(_format_tool_return(part, pending_tool_calls, full, policy))
    for part in grouped["user_prompt"]:
        content = getattr(part, "content", "")
        ts_display = f"{timestamp} " if timestamp else ""
        lines.append(f"💬 {ts_display}>> {_render_user_content(content, full)}")

    indent_max = None if full else 50
    for part in grouped["system_prompt"]:
        lines.extend(
            _format_labeled_part(
                part, "📋 System Prompt:", "dynamic_ref", "Ref", indent_max
            )
        )
    for part in grouped["retry"]:
        lines.extend(
            _format_labeled_part(
                part, "🔄 Retry Prompt:", "tool_name", "Tool", indent_max
            )
        )
    return lines


def _group_request_parts(parts) -> dict[str, list]:
    grouped: dict[str, list] = {
        "user_prompt": [],
        "tool_return": [],
        "system_prompt": [],
        "retry": [],
    }
    kind_to_bucket = {
        "user-prompt": "user_prompt",
        "tool-return": "tool_return",
        "system-prompt": "system_prompt",
        "retry-feedback": "retry",
        "retry-prompt": "retry",
    }
    for part in parts:
        part_kind = getattr(part, "part_kind", "")
        bucket = kind_to_bucket.get(part_kind) if isinstance(part_kind, str) else None
        if bucket is not None:
            grouped[bucket].append(part)
    return grouped


def _format_labeled_part(
    part, heading: str, meta_attr: str, meta_label: str, indent_max: int | None
) -> list[str]:
    lines = [heading]
    meta_value = getattr(part, meta_attr, None)
    if meta_value:
        lines.append(f"  {meta_label}: {meta_value}")
    lines.extend(
        indent_lines(str(getattr(part, "content", "")), 2, max_lines=indent_max)
    )
    return lines


def _render_user_content(content, full: bool = False) -> str:
    """Render a UserPromptPart's content, which may be plain text or a
    multimodal sequence (text interleaved with image/audio/video/document
    attachments)."""
    if isinstance(content, str):
        return content if full else truncate(content, 500)
    if isinstance(content, Sequence):
        rendered = " ".join(format_multimodal_item(item) for item in content)
        return rendered if full else truncate(rendered, 500)
    return str(content) if full else truncate(str(content), 500)


def _format_response(
    msg,
    pending_tool_calls: dict[str, str],
    full: bool = False,
    policy: TranscriptPolicy | None = None,
) -> list[str]:
    """Format a ModelResponse: thinking, then text, then tool calls.

    A policy that drops thinking omits the block rather than shortening it: a
    reader handed the writer's deliberation reads the turn through the writer's
    own blind spots, which is the thing a second reader is meant to escape.
    """
    lines = []
    timestamp = format_timestamp(getattr(msg, "timestamp", None))
    model_name = getattr(msg, "model_name", None)

    ts_display = f"{timestamp} " if timestamp else ""
    lines.append(f"🤖 {ts_display}>>")

    parts = getattr(msg, "parts", [])

    lines.extend(_format_thinking(parts, policy, full))

    text_parts = [p for p in parts if getattr(p, "part_kind", None) == "text"]
    for part in text_parts:
        content = getattr(part, "content", "")
        lines.extend(indent_lines(str(content), 2, max_lines=None if full else 50))

    tool_call_parts = [p for p in parts if getattr(p, "part_kind", None) == "tool-call"]
    for part in tool_call_parts:
        lines.extend(_format_tool_call(part, pending_tool_calls, full, policy))

    if model_name:
        lines.append(f"  🎯 Model: {model_name}")

    return lines


def _format_thinking(
    parts, policy: TranscriptPolicy | None, full: bool = False
) -> list[str]:
    """The writer's own deliberation, unless the policy leaves it out.

    A second reader is handed the turn to escape the writer's blind spots, and
    the deliberation is where those blind spots are spelled out.
    """
    if policy is not None and not policy.include_thinking:
        return []
    lines = []
    for part in parts:
        if getattr(part, "part_kind", None) != "thinking":
            continue
        lines.append("  💭 Thinking:")
        content = getattr(part, "content", "")
        lines.extend(indent_lines(str(content), 4, max_lines=None if full else 10))
    return lines


def _format_tool_call(
    part,
    pending_tool_calls: dict[str, str],
    full: bool = False,
    policy: TranscriptPolicy | None = None,
) -> list[str]:
    """Format a ToolCallPart as ``🧰 {tool_call_id} | {tool_name} {args}``."""
    lines = []
    tool_name = getattr(part, "tool_name", None)
    tool_call_id = getattr(part, "tool_call_id", None)
    args = getattr(part, "args", None)

    if tool_call_id and tool_name:
        pending_tool_calls[tool_call_id] = tool_name

    args_str = format_args(args, full=full, policy=policy, tool_name=tool_name)
    id_display = tool_call_id or "?"
    name_display = tool_name or "unknown"

    lines.append(f"  🧰 {id_display} | {name_display} {args_str}")
    return lines


def _format_tool_return(
    part,
    pending_tool_calls: dict[str, str],
    full: bool = False,
    policy: TranscriptPolicy | None = None,
) -> list[str]:
    """Format a ToolReturnPart as ``🔠 {tool_call_id} | {tool_name} {status}``."""
    lines = []
    tool_name = getattr(part, "tool_name", None)
    tool_call_id = getattr(part, "tool_call_id", None)
    content = getattr(part, "content", "")
    outcome = str(getattr(part, "outcome", "success"))

    # A retried call did not fail — the model was asked to make it again — so it
    # gets its own icon rather than reading as an error.
    status_icon = outcome_icon(outcome)

    id_display = tool_call_id or "?"

    if tool_name:
        name_display = tool_name
    elif tool_call_id and tool_call_id in pending_tool_calls:
        name_display = pending_tool_calls[tool_call_id]
    else:
        name_display = "unknown"

    content_str = str(content) if content else ""
    if full:
        shown = _cap_tool_return(content_str, policy, name_display, outcome)
    else:
        shown = truncate(content_str, 200)

    lines.append(f"  🔠 {id_display} | {name_display} {status_icon}")
    if shown.strip():
        lines.extend(indent_lines(shown, 4, max_lines=None if full else 3))

    return lines


def _cap_tool_return(
    content: str,
    policy: TranscriptPolicy | None,
    tool_name: str | None,
    outcome: str,
) -> str:
    """Cut *content* to the policy's cap, or return it whole.

    Both ends are kept because a one-ended cut can invert what a return says:
    the sentence saying all three failures were retried and passed sits at the
    bottom of the output whose top says three failed.
    """
    if policy is None:
        return content
    cap = policy.tool_return_cap(tool_name, outcome)
    if cap is None:
        return content
    return truncate_head_tail(content, *cap)


def _format_args_whole(args, full: bool) -> str:
    """The arguments as one string, cut only by the width of a preview."""
    if is_empty_tool_args(args):
        return "{}"
    if isinstance(args, dict):
        args_clean = {k: v for k, v in args.items() if k != "dummy"}
        return _dump_truncated(args_clean, full=full)
    if isinstance(args, str):
        parsed = parse_tool_args_value(args)
        if parsed is not None:
            return _dump_truncated(parsed, full=full)
        return args if full else truncate(args, 50)
    return str(args) if full else truncate(str(args), 50)


def _dump_truncated(kwargs: dict, full: bool = False) -> str:
    """Truncate keyword arguments and render as JSON (no truncation when ``full``)."""
    truncated = truncate_tool_args_values(kwargs, full=full)
    try:
        return json.dumps(truncated, ensure_ascii=False)
    except (TypeError, ValueError):
        return str(truncated)
