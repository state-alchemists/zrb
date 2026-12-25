"""A policy that denies an `Edit` that cannot work: a no-op, a missing file, absent text.

An `old_text` that matches only fuzzily is let through, because the tool accepts those.
Applying the edit, and refusing a result that will not parse, belong to the `Edit` tool.
"""

import asyncio
import os
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from zrb.llm.capabilities.sandbox import is_read_allowed_now
from zrb.llm.capabilities.tool_call.file_peek import (
    MAX_PEEK_FILE_BYTES,
    is_peek_blocked,
)
from zrb.llm.contracts.shared.ambient_state import resolve_worktree_path
from zrb.llm.contracts.shared.path_miss import describe_missing_path
from zrb.llm.contracts.util.tool_args import parse_tool_args
from zrb.util.string.fuzzy_match import find_fuzzy_match

if TYPE_CHECKING:
    from zrb.llm.contracts.types import ToolCallPart
    from zrb.llm.contracts.ui.any_agent_output import AnyAgentOutput


async def replace_in_file_validation_policy(
    ui: "AnyAgentOutput",
    call: "ToolCallPart",
    next_handler: Callable[["AnyAgentOutput", "ToolCallPart"], Awaitable[Any]],
) -> Any:
    """Deny an `Edit` call that is a no-op, targets a missing file, or whose old_text is absent."""
    # lazy: zrb internal (heavy via transitive)
    from zrb.llm.contracts.types import ToolDenied

    if call.tool_name != "Edit":
        return await next_handler(ui, call)

    args = parse_tool_args(call)
    if args is None:
        return await next_handler(ui, call)

    path = args.get("path")
    old_text = args.get("old_text")
    new_text = args.get("new_text")

    if path is None or old_text is None or new_text is None:
        return await next_handler(ui, call)

    if old_text == new_text:
        return ToolDenied(
            "Old text and new text are identical. "
            "[SYSTEM SUGGESTION]: no edit is needed here — old_text and "
            "new_text must differ."
        )

    abs_path = resolve_worktree_path(str(path))
    if is_peek_blocked(abs_path, write=True):
        # Not ours to judge: answering "old_text not found" would tell the model
        # whether a guess occurs in a file the sandbox gate is about to refuse.
        return await next_handler(ui, call)

    denial = await asyncio.to_thread(
        _validate_replace_target, str(path), abs_path, str(old_text)
    )
    if denial is not None:
        return ToolDenied(denial)

    return await next_handler(ui, call)


def _validate_replace_target(path: str, abs_path: str, old_text: str) -> str | None:
    """Validate that *abs_path* is an editable file containing *old_text*."""
    if not os.path.exists(abs_path):
        hint = describe_missing_path(path, abs_path, is_read_allowed_now)
        hint = f"{hint} " if hint else ""
        return (
            f"File not found: {path} (resolved to {abs_path}). "
            f"[SYSTEM SUGGESTION]: {hint}"
            "A relative path resolves against the current directory, not the "
            "project root. Use LS to confirm the path."
        )

    if not os.path.isfile(abs_path):
        return f"Error reading file {path}: not a regular file."

    # Accept fuzzy matches too, as the Edit tool does.
    try:
        file_size = os.path.getsize(abs_path)
        if file_size > MAX_PEEK_FILE_BYTES:
            return (
                f"Error reading file {path}: file size ({file_size} bytes) exceeds "
                f"the {MAX_PEEK_FILE_BYTES} byte limit."
            )
        with open(abs_path, "r", encoding="utf-8") as f:
            content = f.read()
        if old_text not in content and find_fuzzy_match(content, old_text) is None:
            return (
                f"Old text not found in {path}. Please read the file first. "
                "[SYSTEM SUGGESTION]: Read the file to get its exact current "
                "content, then retry with old_text copied from that content."
            )
    except Exception as e:
        return f"Error reading file {path}: {e}"

    return None
