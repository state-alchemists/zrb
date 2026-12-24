"""The leaf pieces of a transcript: how one value, line or argument list is cut and shown."""

import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from zrb.config.config import CFG
from zrb.llm.contracts.util.tool_args import (
    is_empty_tool_args,
    parse_tool_args_value,
    truncate_tool_args_values,
)
from zrb.util.truncate import truncate_display, truncate_head_tail

_OUTCOME_ICONS = {"success": "✅", "retried": "🔄"}


def outcome_icon(outcome: object) -> str:
    """The icon for a tool outcome, shared so the transcript and its replay agree.

    A retried call did not fail — the model was asked to make it again — so it
    must not read as an error in either place. Anything unrecognized does.
    """
    return _OUTCOME_ICONS.get(str(outcome), "❌")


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


def render_user_content(content, full: bool = False) -> str:
    """Render a UserPromptPart's content, which may be plain text or a
    multimodal sequence (text interleaved with image/audio/video/document
    attachments)."""
    if isinstance(content, str):
        return content if full else truncate(content, 500)
    if isinstance(content, Sequence):
        rendered = " ".join(format_multimodal_item(item) for item in content)
        return rendered if full else truncate(rendered, 500)
    return str(content) if full else truncate(str(content), 500)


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
