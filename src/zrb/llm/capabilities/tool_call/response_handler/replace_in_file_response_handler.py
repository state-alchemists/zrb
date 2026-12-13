"""Editing an `Edit` call's replacement text through an external diff command.

Writes `old_text` and `new_text` to temporary files, runs `CFG.DIFF_EDIT_COMMAND_TPL` over
them, and approves with whatever `new_text` now holds; a command that changes nothing
says so and returns no verdict. Every other tool, and every other reply, is passed on.
"""

import os
import tempfile
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from zrb.config.config import CFG
from zrb.llm.contracts.util.tool_args import parse_tool_args

if TYPE_CHECKING:
    from zrb.llm.contracts.ui.any_agent_output import AnyAgentOutput
    from zrb.llm.engine.agent.types import ToolCallPart


async def replace_in_file_response_handler(
    ui: "AnyAgentOutput",
    call: "ToolCallPart",
    response: str,
    next_handler: Callable[["AnyAgentOutput", Any, str], Awaitable[Any]],
) -> Any:
    # lazy: zrb internal (heavy via transitive)
    from zrb.llm.engine.agent.types import ToolApproved

    if call.tool_name != "Edit":
        return await next_handler(ui, call, response)

    if response.lower() not in ("e", "edit"):
        return await next_handler(ui, call, response)

    args = parse_tool_args(call)
    if args is None:
        return await next_handler(ui, call, response)

    old_text = args.get("old_text", "")
    new_text = args.get("new_text", "")

    with tempfile.NamedTemporaryFile(mode="w+", delete=False, suffix=".old") as tf_old:
        tf_old.write(old_text)
        old_path = tf_old.name

    with tempfile.NamedTemporaryFile(mode="w+", delete=False, suffix=".new") as tf_new:
        tf_new.write(new_text)
        new_path = tf_new.name

    try:
        cmd_tpl = CFG.DIFF_EDIT_COMMAND_TPL
        cmd = cmd_tpl.format(old=old_path, new=new_path)

        await ui.input.run_interactive_command(cmd, shell=True)

        with open(new_path, "r", encoding="utf-8") as f:
            edited_new_text = f.read()

        if edited_new_text != new_text:
            new_args = dict(args)
            new_args["new_text"] = edited_new_text
            ui.append_to_output("\n  ✅ Replacement modified.")
            return ToolApproved(override_args=new_args)
        else:
            ui.append_to_output("\n  🔹 No changes made.")
            return None

    except Exception as e:
        ui.append_to_output(f"\n  ❌ Error during diff edit: {e}")
        return None
    finally:
        if os.path.exists(old_path):
            os.remove(old_path)
        if os.path.exists(new_path):
            os.remove(new_path)
