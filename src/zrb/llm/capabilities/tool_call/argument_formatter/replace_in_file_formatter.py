"""An `Edit` call's arguments shown as a diff before it is approved.

The diff is taken against the file as it is now, and `None` comes back whenever there is
nothing to show, so the plain argument dump stands. Building the diff is `util`'s job.
"""

import asyncio
import os
from typing import TYPE_CHECKING

from zrb.config.config import CFG
from zrb.llm.capabilities.tool_call.argument_formatter.util import (
    format_diff,
    render_indented_markdown,
)
from zrb.llm.capabilities.tool_call.file_peek import (
    MAX_PEEK_FILE_BYTES,
    is_peek_blocked,
)
from zrb.llm.contracts.shared.ambient_state import resolve_worktree_path
from zrb.llm.contracts.util.tool_args import parse_tool_args

if TYPE_CHECKING:
    from zrb.llm.contracts.types import ToolCallPart
    from zrb.llm.contracts.ui.any_agent_output import AnyAgentOutput


async def replace_in_file_formatter(
    ui: "AnyAgentOutput",
    call: "ToolCallPart",
    args_section: str,
) -> str | None:
    """Show a git-style diff for an `Edit` tool call."""
    if call.tool_name != "Edit":
        return None

    try:
        args = parse_tool_args(call)
        if args is None:
            return None

        path = args.get("path")
        old_text = args.get("old_text")
        new_text = args.get("new_text")
        count = args.get("count", -1)

        if not path or old_text is None or new_text is None:
            return None

        # Blocking IO/CPU; inline it would freeze the TUI event loop.
        return await asyncio.to_thread(_format_replace, path, old_text, new_text, count)

    except Exception as e:
        CFG.LOGGER.debug(f"Failed to format Edit diff: {e}")
        return None


def _format_replace(path, old_text, new_text, count) -> str | None:
    abs_path = resolve_worktree_path(str(path))
    if is_peek_blocked(abs_path, write=True):
        # A diff would show the very file the sandbox gate is about to refuse.
        return None
    if not os.path.isfile(abs_path):
        return None
    if os.path.getsize(abs_path) > MAX_PEEK_FILE_BYTES:
        return None

    with open(abs_path, "r", encoding="utf-8") as f:
        content = f.read()

    if old_text not in content:
        return None
    if isinstance(count, int) and 0 < count < content.count(old_text):
        # `Edit` refuses a count below its matches, so a diff of the first
        # ones would preview a change that is never written.
        return None

    new_content = content.replace(old_text, new_text, count)
    if content == new_content:
        return None

    diff_md = format_diff(content, new_content, path)
    if not diff_md:
        return None

    formatted_diff = render_indented_markdown(diff_md)

    return f"       📄 File: {path}\n{formatted_diff}\n"
