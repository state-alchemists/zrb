"""The default channel: asks the user through the terminal UI.

One `ask_user` prompt answers for approve, deny, and edit. An edited call goes to
the UI's response handlers first, and the raw-arguments editor is the fallback.
`notify` is a status line appended to the output.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from zrb.config.config import CFG
from zrb.llm.capabilities.approval.any_approval_channel import (
    AnyApprovalChannel,
    ApprovalContext,
    ApprovalResult,
)
from zrb.llm.capabilities.tool_call.edit_util import edit_content_via_editor
from zrb.llm.capabilities.tool_call.handler import (
    APPROVE_RESPONSES,
    DENY_RESPONSES,
    MAX_DENIAL_REASON_CHARS,
    ToolCallHandler,
    run_response_handlers,
)
from zrb.util.truncate import truncate_chars

if TYPE_CHECKING:
    from zrb.llm.contracts.types import ToolCallPart
    from zrb.llm.contracts.ui.any_agent_output import AnyAgentOutput
    from zrb.llm.presentation.ui.any_ui import AnyUI


class TerminalApprovalChannel(AnyApprovalChannel):
    """Default approval channel: asks through the UI's ``ask_user``."""

    def __init__(self, ui: "AnyUI"):
        self._ui = ui

    async def request_approval(
        self,
        context: ApprovalContext,
    ) -> ApprovalResult:
        """Ask through the terminal UI and return the user's decision."""
        CFG.LOGGER.debug(
            f"TerminalApprovalChannel START request_approval for {context.tool_name}"
        )
        CFG.LOGGER.debug(
            f"TerminalApprovalChannel context.tool_args: {context.tool_args}"
        )

        # lazy: zrb internal (heavy via transitive)
        from zrb.llm.contracts.types import ToolCallPart

        call = ToolCallPart(
            tool_name=context.tool_name,
            args=context.tool_args,
            tool_call_id=context.tool_call_id,
        )

        # The UI's handler carries its formatters and policies.
        handler = self._ui.tools.tool_call_handler or ToolCallHandler()

        message = await handler.format_approval_message(self._ui, call)
        CFG.LOGGER.debug(
            "TerminalApprovalChannel Got confirmation message, about to display to user"
        )
        user_response = await self._ask_user(message)
        return await self._resolve_response(context, handler, call, user_response)

    async def notify(
        self,
        message: str,
        context: ApprovalContext | None = None,
    ) -> None:
        """Display notification to terminal."""
        self._ui.append_to_output(f"  {message}")

    async def _ask_user(self, message: str) -> str:
        # One leading "\n"; see `ToolCallHandler.handle`.
        self._ui.append_to_output(f"\n{message}", end="")

        CFG.LOGGER.debug("TerminalApprovalChannel Waiting for user input via CLI...")

        user_input = await self._ui.input.ask_user("", output_to_parent=f"\n{message}")
        user_response = user_input.strip()

        CFG.LOGGER.debug(
            f"TerminalApprovalChannel Got user response: '{user_response}'"
        )
        return user_response

    async def _resolve_response(
        self,
        context: ApprovalContext,
        handler: ToolCallHandler,
        call: "ToolCallPart",
        user_response: str,
    ) -> ApprovalResult:
        answer = user_response.lower()
        if answer in APPROVE_RESPONSES:
            return ApprovalResult(approved=True)
        if answer in DENY_RESPONSES:
            return ApprovalResult(approved=False, message="User denied")

        if answer in ("e", "edit"):
            # The UI's response handlers (e.g. the diff-aware file-edit one)
            # go first; the raw-args editor is the fallback.
            result = await self._handle_via_response_handler(
                handler, call, user_response
            )
            if result is not None:
                return result
            return await self._handle_edit(context)

        reason = truncate_chars(user_response, MAX_DENIAL_REASON_CHARS)
        return ApprovalResult(approved=False, message=f"User denied with: {reason}")

    async def _handle_via_response_handler(
        self,
        handler: ToolCallHandler,
        call: "ToolCallPart",
        response: str,
    ) -> ApprovalResult | None:
        """Offer the edit to the handler's response handlers, as `handle` does."""
        # lazy: zrb internal (heavy via transitive)
        from zrb.llm.contracts.types import ToolApproved, ToolDenied

        async def not_handled(
            ui: "AnyAgentOutput", call: "ToolCallPart", response: str
        ) -> ToolDenied:
            return ToolDenied("Edit not handled")

        result = await run_response_handlers(
            handler.get_response_handlers(), self._ui, call, response, not_handled
        )
        if isinstance(result, ToolApproved):
            return ApprovalResult(approved=True, override_args=result.override_args)
        return None

    async def _handle_edit(self, context: ApprovalContext) -> ApprovalResult:
        """Handle edit mode - open editor for new arguments."""
        current_args = context.tool_args or {}

        # Two-space indent matches other mid-turn status lines.
        args_str = json.dumps(current_args, indent=2, default=str)
        self._ui.append_to_output(f"\n  📝 Current arguments:\n```\n{args_str}\n```\n")
        self._ui.append_to_output("  Opening editor...\n")

        new_args = await edit_content_via_editor(self._ui, current_args)

        if new_args is None:
            return ApprovalResult(
                approved=False, message="Failed to parse edited content"
            )

        if new_args == current_args:
            self._ui.append_to_output("  🔹 No changes made, approving original.\n")
            return ApprovalResult(approved=True)

        self._ui.append_to_output("  ✅ Approved with edited arguments.\n")
        return ApprovalResult(approved=True, override_args=new_args)
