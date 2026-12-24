"""What a stream event, or a finished run, carries that the transcript shows."""

from typing import TYPE_CHECKING, Any

from zrb.llm.contracts.util.tool_args import (
    is_empty_tool_args,
    parse_tool_args_value,
    truncate_tool_args_values,
)

if TYPE_CHECKING:
    from zrb.llm.contracts.types import AgentStreamEvent, RunUsage, ToolCallEvent


def get_event_part_args(
    event: "AgentStreamEvent | ToolCallEvent", full: bool = False
) -> Any:
    """The event part's tool-call args, values truncated unless `full`."""
    if not hasattr(event, "part"):
        return {}
    part = getattr(event, "part")
    if not hasattr(part, "args"):
        return {}
    args = getattr(part, "args")
    if is_empty_tool_args(args):
        return {}
    parsed = parse_tool_args_value(args)
    if parsed is not None:
        return truncate_tool_args_values(parsed, full=full)
    return args


def get_event_part_content(event: "AgentStreamEvent") -> str:
    if not hasattr(event, "part"):
        return ""
    part = getattr(event, "part")
    if hasattr(part, "content"):
        return getattr(part, "content")
    return ""


def last_request_usage(result: Any) -> Any:
    """The last `ModelResponse`'s per-request usage = current context size.

    `RunUsage` sums the whole run, so it cannot report window occupancy.
    """
    for message in reversed(result.all_messages()):
        usage = getattr(message, "usage", None)
        if usage is not None:
            return usage
    return None


def format_usage_line(usage: "RunUsage") -> str:
    """The one-line summary of a run's `RunUsage` the transcript ends with."""
    return " ".join(
        [
            "💸",
            f"(Requests: {usage.requests} |",
            f"Tool Calls: {usage.tool_calls} |",
            f"Total: {usage.total_tokens})",
            f"Input: {usage.input_tokens} |",
            f"Audio Input: {usage.input_audio_tokens} |",
            f"Output: {usage.output_tokens} |",
            f"Audio Output: {usage.output_audio_tokens} |",
            f"Cache Read: {usage.cache_read_tokens} |",
            f"Cache Write: {usage.cache_write_tokens} |",
            f"Details: {usage.details}",
        ]
    )
