"""Deferred-tool-call processing for `run_agent`.

Each call in a `DeferredToolRequests` goes through the approval cascade in
`deferred_calls_cascade.resolve_approval`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from zrb.config.config import CFG
from zrb.llm.capabilities.hook.builtin.memory_cue import cue_guard_batch
from zrb.llm.capabilities.hook.contracts.types import HookEvent
from zrb.llm.capabilities.hook.manager import HookManager
from zrb.llm.capabilities.tool_call.judge_note import remove_judge_note
from zrb.llm.capabilities.tool_call.override_registry import (
    record_override,
    remove_override,
)
from zrb.llm.contracts.util.tool_args import parse_tool_args
from zrb.llm.engine.agent.run.approval_prompt import parse_tool_input
from zrb.llm.engine.agent.run.deferred_calls_cascade import resolve_approval
from zrb.llm.engine.agent.run.hook_result_extractor import (
    PreToolDecision,
    extract_pre_tool_decision,
)

if TYPE_CHECKING:
    from pydantic_ai import DeferredToolRequests, DeferredToolResults
    from pydantic_ai.messages import ToolCallPart

    from zrb.llm.capabilities.approval.any_approval_channel import AnyApprovalChannel
    from zrb.llm.contracts.shared.agent_state import AnyToolConfirmation
    from zrb.llm.presentation.ui.any_ui import AnyUI


async def process_deferred_requests(
    result_output: "DeferredToolRequests",
    effective_tool_confirmation: AnyToolConfirmation,
    ui: AnyUI,
    hook_manager: HookManager,
    approval_channel: "AnyApprovalChannel | None" = None,
) -> "DeferredToolResults | None":
    """Run approval flow for each deferred call. Returns None if there are no requests."""
    # lazy: heavy third-party
    from pydantic_ai import DeferredToolResults

    all_requests = (result_output.calls or []) + (result_output.approvals or [])
    if not all_requests:
        return None

    current_results = DeferredToolResults()
    try:
        with cue_guard_batch():
            await _resolve_requests(
                all_requests,
                current_results,
                effective_tool_confirmation,
                ui,
                hook_manager,
                approval_channel,
            )
    except BaseException:
        # A turn cancelled mid-batch drops every approval, so an edit recorded
        # for an earlier call in it would otherwise wait in the process-global
        # registry for a call that never executes.
        for tool_call_id in current_results.approvals:
            remove_override(tool_call_id)
        raise
    return current_results


def rebuild_for_denials(
    current_results: "DeferredToolResults",
) -> "DeferredToolResults":
    """Return a copy with `calls={}` if any approval was denied, else the same object."""
    # lazy: heavy third-party
    from pydantic_ai import DeferredToolResults, ToolDenied

    has_denials = any(
        isinstance(v, ToolDenied) for v in current_results.approvals.values()
    )
    if not has_denials:
        return current_results

    CFG.LOGGER.debug("Tool was denied, clearing calls in deferred results")
    for tool_call_id in current_results.calls:
        remove_override(tool_call_id)
    return DeferredToolResults(
        calls={},
        approvals=current_results.approvals,
        metadata=current_results.metadata,
    )


async def _resolve_requests(
    all_requests: "list[ToolCallPart]",
    current_results: "DeferredToolResults",
    effective_tool_confirmation: AnyToolConfirmation,
    ui: AnyUI,
    hook_manager: HookManager,
    approval_channel: "AnyApprovalChannel | None",
) -> None:
    """Resolve each call's approval into *current_results*, in order."""
    for call in all_requests:
        # The judge's line is released however this call ends, including a turn
        # cancelled while the prompt was waiting: the registry is process-global,
        # so a note left behind outlives the approval that never happened.
        try:
            await _resolve_call(
                call,
                current_results,
                effective_tool_confirmation,
                ui,
                hook_manager,
                approval_channel,
            )
        finally:
            remove_judge_note(call.tool_call_id)


async def _resolve_call(
    call: "ToolCallPart",
    current_results: "DeferredToolResults",
    effective_tool_confirmation: AnyToolConfirmation,
    ui: AnyUI,
    hook_manager: HookManager,
    approval_channel: "AnyApprovalChannel | None",
) -> None:
    """Store *call*'s verdict in *current_results*; a denial also drops its call slot.

    PreToolUse may deny, allow, or rewrite args. Auto-approved tools never reach
    here and fire it at execution time instead (no double-fire). PostToolUse
    fires at execution, not approval.
    """
    # lazy: heavy third-party
    from pydantic_ai import ToolApproved, ToolDenied

    pre = await _apply_pre_tool_use_hook(call, hook_manager)
    if pre.deny:
        current_results.approvals[call.tool_call_id] = ToolDenied(
            pre.reason or "Tool execution blocked by PreToolUse hook"
        )
        _remove_denied_call(current_results, call.tool_call_id)
        return

    result: "ToolApproved | ToolDenied" = (
        ToolApproved()
        if pre.allow
        else await resolve_approval(
            call,
            ui,
            effective_tool_confirmation,
            approval_channel,
            hook_manager,
            force_ask=pre.force_prompt,
        )
    )
    current_results.approvals[call.tool_call_id] = result
    _record_override_if_edited(call, result)

    if isinstance(result, ToolDenied):
        _remove_denied_call(current_results, call.tool_call_id)
        CFG.LOGGER.debug("Tool denied, removed from calls")


def _record_override_if_edited(call: "ToolCallPart", result: object) -> None:
    """Record an edited `ToolApproved` so the tool result tells the model its args changed.

    `getattr` because some approval paths return a duck-typed stand-in
    without `override_args`.
    """
    # lazy: heavy third-party
    from pydantic_ai import ToolApproved

    if not isinstance(result, ToolApproved):
        return
    override_args = getattr(result, "override_args", None)
    if override_args is None:
        return
    # Unparseable args: an empty baseline still reports every edited key.
    original_args = parse_tool_args(call) or {}
    record_override(call.tool_call_id, original_args, override_args)


async def _apply_pre_tool_use_hook(
    call: "ToolCallPart", hook_manager: HookManager
) -> PreToolDecision:
    """Fire PreToolUse for *call* and apply the argument rewrite it asks for."""
    hook_results = await hook_manager.execute_hooks(
        HookEvent.PRE_TOOL_USE,
        {
            "tool": call.tool_name,
            "args": call.args,
            "call_id": call.tool_call_id,
        },
        tool_name=call.tool_name,
        tool_input=parse_tool_input(call.args),
    )
    pre = extract_pre_tool_decision(hook_results)
    if pre.updated_input is not None:
        # `updatedInput` is the call's new input, not a patch on the old one: a
        # key the hook leaves out is removed, which is how an approval hook
        # strips an argument such as `dangerously_skip_sandbox`. Copied first
        # because a Python hook can hand back the very dict it was given.
        replacement = dict(pre.updated_input)
        if isinstance(call.args, dict):
            call.args.clear()
            call.args.update(replacement)
        else:
            # A streamed call carries its arguments as a JSON string, and
            # approval executes whatever the part holds.
            call.args = replacement
    return pre


def _remove_denied_call(
    current_results: "DeferredToolResults", tool_call_id: str
) -> None:
    """Drop the call slot a denied call would have executed from."""
    current_results.calls.pop(tool_call_id, None)
