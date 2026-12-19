"""Interactive approval delivery and permission-hook announcements."""

from __future__ import annotations

import inspect
import json
from typing import TYPE_CHECKING

from zrb.config.config import CFG
from zrb.llm.capabilities.approval.any_approval_channel import ApprovalContext
from zrb.llm.capabilities.hook.contracts.types import HookEvent
from zrb.llm.capabilities.hook.manager import HookManager
from zrb.llm.capabilities.tool_call.handler import ToolCallHandler
from zrb.llm.contracts.util.tool_args import parse_tool_args
from zrb.llm.engine.agent.run.hook_result_extractor import extract_permission_decision

if TYPE_CHECKING:
    from pydantic_ai import ToolApproved, ToolDenied
    from pydantic_ai.messages import ToolCallPart

    from zrb.llm.capabilities.approval.any_approval_channel import AnyApprovalChannel
    from zrb.llm.contracts.shared.agent_state import AnyToolConfirmation
    from zrb.llm.presentation.ui.any_ui import AnyUI


def parse_tool_input(args: object) -> object:
    """Parse JSON-string args into a dict for hook ``tool_input`` payloads."""
    if isinstance(args, str):
        try:
            return json.loads(args)
        except json.JSONDecodeError:
            return args
    return args


async def apply_permission_request_hook(
    call: "ToolCallPart", hook_manager: "HookManager | None"
) -> "ToolApproved | ToolDenied | None":
    """Fire PermissionRequest once auto-resolve stages are exhausted."""
    if hook_manager is None:
        return None
    perm_results = await hook_manager.execute_hooks(
        HookEvent.PERMISSION_REQUEST,
        {"tool": call.tool_name, "args": call.args},
        tool_name=call.tool_name,
        tool_input=parse_tool_input(call.args),
        message=f"Approval requested to run {call.tool_name}",
    )
    perm_decision = extract_permission_decision(perm_results)
    if perm_decision == "allow":
        # lazy: heavy third-party
        from pydantic_ai import ToolApproved

        return ToolApproved()
    if perm_decision == "deny":
        # lazy: heavy third-party
        from pydantic_ai import ToolDenied

        return ToolDenied("Denied by PermissionRequest hook")
    return None


async def announce_permission_resolved(
    call: "ToolCallPart",
    verdict: "ToolApproved | ToolDenied | None",
    hook_manager: "HookManager | None",
) -> None:
    """Emit observe-only PermissionResolved once an interactive prompt settles."""
    if hook_manager is None:
        return
    # lazy: heavy third-party
    from pydantic_ai import ToolDenied

    await hook_manager.execute_hooks(
        HookEvent.PERMISSION_RESOLVED,
        {
            "tool": call.tool_name,
            "approved": (
                None if verdict is None else not isinstance(verdict, ToolDenied)
            ),
        },
        tool_name=call.tool_name,
    )


async def request_via_approval_channel(
    call: "ToolCallPart", approval_channel: "AnyApprovalChannel"
) -> "ToolApproved | ToolDenied":
    """Request approval over an external approval channel."""
    CFG.LOGGER.debug(f"Using approval channel for {call.tool_name}")
    context = ApprovalContext(
        tool_name=call.tool_name,
        tool_args=parse_tool_args(call) or {},
        tool_call_id=call.tool_call_id,
    )
    CFG.LOGGER.debug("Calling approval_channel.request_approval()...")
    approval_result = await approval_channel.request_approval(context)
    CFG.LOGGER.debug(f"Approval channel returned: approved={approval_result.approved}")
    return approval_result.to_pydantic_result()


async def confirm_via_cli(
    call: "ToolCallPart", ui: AnyUI, effective_tool_confirmation: AnyToolConfirmation
) -> "ToolApproved | ToolDenied | None":
    """Fall back to the interactive CLI tool-confirmation handler."""
    CFG.LOGGER.debug(f"Using CLI fallback for {call.tool_name}")
    if isinstance(effective_tool_confirmation, ToolCallHandler):
        result = await effective_tool_confirmation.handle(ui, call)
        CFG.LOGGER.debug(f"CLI handler returned: {result}")
        return result
    if callable(effective_tool_confirmation):
        res = effective_tool_confirmation(call)
        if inspect.isawaitable(res):
            res = await res
        CFG.LOGGER.debug(f"CLI callable returned: {res}")
        return res
    return None
