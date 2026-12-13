"""A policy that denies a `Read` whose path does not resolve to an existing file.

The refusal names the absolute path it tried, so a relative path resolved against the
wrong directory is visible in the answer. Whether the bytes can be read at all is the
`Read` tool's own question.
"""

import os
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from zrb.llm.contracts.util.tool_args import parse_tool_args

if TYPE_CHECKING:
    from zrb.llm.contracts.ui.any_agent_output import AnyAgentOutput
    from zrb.llm.engine.agent.types import ToolCallPart


async def read_file_validation_policy(
    ui: "AnyAgentOutput",
    call: "ToolCallPart",
    next_handler: Callable[["AnyAgentOutput", "ToolCallPart"], Awaitable[Any]],
) -> Any:
    """Deny a `Read` call whose file does not exist."""
    # lazy: zrb internal (heavy via transitive)
    from zrb.llm.engine.agent.types import ToolDenied

    if call.tool_name != "Read":
        return await next_handler(ui, call)

    args = parse_tool_args(call)
    if args is None:
        return await next_handler(ui, call)

    path = args.get("path")
    if path:
        abs_path = os.path.abspath(os.path.expanduser(str(path)))
        if not os.path.exists(abs_path):
            return ToolDenied(
                f"File not found: {path} (resolved to {abs_path}). "
                "[SYSTEM SUGGESTION]: a relative path resolves against the "
                "current directory, not the project root. Use LS to see "
                "what is actually there before guessing another path."
            )

    return await next_handler(ui, call)
