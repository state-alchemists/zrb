"""Rendering one request or response of a history, a part at a time."""

from zrb.llm.contracts.util.history_text import (
    TranscriptPolicy,
    format_args,
    format_timestamp,
    indent_lines,
    outcome_icon,
    render_user_content,
    truncate,
)
from zrb.util.truncate import truncate_head_tail


def format_request(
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
        part_timestamp = format_timestamp(getattr(part, "timestamp", None)) or timestamp
        ts_display = f"{part_timestamp} " if part_timestamp else ""
        lines.append(f"💬 {ts_display}>> {render_user_content(content, full)}")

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


def format_response(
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
