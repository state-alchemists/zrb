"""Utility for formatting pydantic-ai conversation history into human-readable text."""

from collections.abc import Sequence
from typing import TYPE_CHECKING

from zrb.config.config import CFG
from zrb.llm.contracts.util.history_messages import format_request, format_response
from zrb.llm.contracts.util.history_text import (  # noqa: F401 -- re-exported
    TranscriptPolicy,
    format_args,
    format_multimodal_item,
    format_timestamp,
    indent_lines,
    outcome_icon,
    render_user_content,
    render_user_prompt_content,
    truncate,
)
from zrb.llm.contracts.util.live_context_block import split_live_context
from zrb.llm.contracts.util.synthetic_part import without_synthetic_parts

if TYPE_CHECKING:
    from zrb.llm.contracts.types import ModelMessage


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
    parts count. The conversation may have been rewritten by a compaction, so
    the turns it wrote are dropped first: a recall entry holding the kept tail
    is a forty-thousand-character draft nobody meant to type, and one holding
    the summary is a wall of handover offered as the next message. The caller
    seeds recall and nothing else, which is why the rule lives here rather than
    in each of them.
    """
    texts: list[str] = []
    for msg in without_synthetic_parts(messages):
        if getattr(msg, "kind", None) != "request":
            continue
        for part in getattr(msg, "parts", []) or []:
            if getattr(part, "part_kind", None) != "user-prompt":
                continue
            content = getattr(part, "content", "") or ""
            content = _strip_live_context(content)
            text = render_user_content(content, full=True)
            if text.strip():
                texts.append(text)
    texts.reverse()
    return texts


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
            lines.extend(format_request(msg, pending_tool_calls, full, policy))
        elif kind == "response":
            lines.extend(format_response(msg, pending_tool_calls, full, policy))

    result = "\n".join(lines)
    if not full and len(result) > max_length:
        truncate_msg = (
            f"\n... (truncated, showing {max_length} of {len(result)} characters)"
        )
        result = result[:max_length] + truncate_msg

    return result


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
