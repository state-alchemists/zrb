"""A policy that denies a `Read` whose path does not resolve to an existing file.

The refusal names the absolute path it tried, so a relative path resolved against the
wrong directory is visible in the answer. Whether the bytes can be read at all is the
`Read` tool's own question.
"""

import asyncio
import os
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from zrb.llm.capabilities.sandbox import is_read_allowed_now
from zrb.llm.capabilities.tool_call.file_peek import is_peek_blocked
from zrb.llm.contracts.shared.ambient_state import resolve_worktree_path
from zrb.llm.contracts.shared.path_miss import describe_missing_path
from zrb.llm.contracts.util.tool_args import parse_tool_args

if TYPE_CHECKING:
    from zrb.llm.contracts.types import ToolCallPart
    from zrb.llm.contracts.ui.any_agent_output import AnyAgentOutput


async def read_file_validation_policy(
    ui: "AnyAgentOutput",
    call: "ToolCallPart",
    next_handler: Callable[["AnyAgentOutput", "ToolCallPart"], Awaitable[Any]],
) -> Any:
    """Deny a `Read` call whose file does not exist."""
    # lazy: zrb internal (heavy via transitive)
    from zrb.llm.contracts.types import ToolDenied

    if call.tool_name != "Read":
        return await next_handler(ui, call)

    args = parse_tool_args(call)
    if args is None:
        return await next_handler(ui, call)

    path = args.get("path")
    if path:
        abs_path = resolve_worktree_path(str(path))
        if is_peek_blocked(abs_path):
            # "File not found" vs. a pass would tell whether a protected path exists.
            return await next_handler(ui, call)
        if not os.path.exists(abs_path):
            hint = await asyncio.to_thread(
                describe_missing_path, str(path), abs_path, is_read_allowed_now
            )
            hint = f"{hint} " if hint else ""
            return ToolDenied(
                f"File not found: {path} (resolved to {abs_path}). "
                f"[SYSTEM SUGGESTION]: {hint}A relative path resolves against "
                "the current directory, not the project root. Use LS to see "
                "what is actually there before guessing another path."
            )

    return await next_handler(ui, call)
