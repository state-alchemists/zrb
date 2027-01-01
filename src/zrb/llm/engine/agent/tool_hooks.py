"""Claude-compatible PreToolUse, PostToolUse, and PostToolUseFailure hooks."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from zrb.config.config import CFG
from zrb.llm.capabilities.hook.builtin.memory_cue import cue_guard_step_batch
from zrb.llm.capabilities.hook.contracts.types import HookEvent
from zrb.llm.capabilities.hook.manager import get_run_hook_manager
from zrb.llm.contracts.shared.agent_state import get_current_turn_id
from zrb.llm.contracts.shared.agent_tool_result import tool_return
from zrb.llm.engine.agent.run.hook_result_extractor import (
    extract_post_tool_decision,
    extract_pre_tool_decision,
)

if TYPE_CHECKING:
    from pydantic_ai import RunContext, ToolReturn


async def fire_pre_tool_use(
    name: str, tool_args: dict[str, object], ctx: "RunContext[None]"
) -> dict[str, object] | "ToolReturn":
    """Fire PreToolUse for a tool about to execute (Claude-compatible).

    Skipped when ``ctx.tool_call_approved`` is True because PreToolUse already
    fired before approval on the deferred path. Returns the (possibly rewritten)
    ``tool_args``, or a blocking ``ToolReturn`` if a hook denied the call.
    """
    if getattr(ctx, "tool_call_approved", False):
        return tool_args
    with cue_guard_step_batch(_step_batch_id(ctx)):
        results = await get_run_hook_manager().execute_hooks(
            HookEvent.PRE_TOOL_USE,
            {
                "tool": name,
                "args": tool_args,
                "call_id": getattr(ctx, "tool_call_id", None),
            },
            tool_name=name,
            tool_input=tool_args,
        )
    decision = extract_pre_tool_decision(results)
    if decision.deny:
        return tool_return(
            f"Blocked by PreToolUse hook: {decision.reason or 'tool call denied'}",
            blocked=True,
        )
    if decision.force_prompt:
        CFG.LOGGER.debug(
            f"PreToolUse hook requested 'ask' for {name} on the execution-time "
            "path (no prompt mechanism); proceeding."
        )
    if decision.updated_input is not None and isinstance(tool_args, dict):
        return dict(decision.updated_input)
    return tool_args


async def fire_post_tool_use(
    name: str, tool_args: dict[str, object], result: "ToolReturn"
) -> "ToolReturn":
    """Fire PostToolUse after a successful tool call (Claude-compatible).

    A hook may block the result, replace its model-facing content via
    ``updatedToolOutput``, or append ``additionalContext``.
    """
    # lazy: heavy third-party deferral
    from pydantic_ai import ToolReturn

    results = await get_run_hook_manager().execute_hooks(
        HookEvent.POST_TOOL_USE,
        {"tool": name, "args": tool_args, "result": result},
        tool_name=name,
        tool_input=tool_args,
        tool_response=_create_tool_response_payload(result),
    )
    decision = extract_post_tool_decision(results)
    if decision.block:
        return tool_return(
            f"Tool result blocked by PostToolUse hook: {decision.reason or ''}",
            blocked=True,
        )
    if decision.updated_output is not None and isinstance(result, ToolReturn):
        result = ToolReturn(
            return_value=decision.updated_output,
            content=result.content,
            metadata=result.metadata,
        )
    if decision.additional_context:
        result = append_tool_context(result, decision.additional_context)
    return result


async def fire_post_tool_use_failure(
    name: str, tool_args: dict[str, object], error: Exception
) -> None:
    """Fire PostToolUseFailure after a tool raised (observe-only, never raises)."""
    try:
        error_text = str(error)
        await get_run_hook_manager().execute_hooks(
            HookEvent.POST_TOOL_USE_FAILURE,
            {"tool": name, "args": tool_args, "error": error_text},
            tool_name=name,
            tool_input=tool_args,
            error=error_text,
        )
    except Exception:
        CFG.LOGGER.debug("PostToolUseFailure hook raised", exc_info=True)


def append_tool_context(result: object, extra: str) -> "ToolReturn":
    """Append a hook's additional context to a tool's model-facing output."""
    # lazy: heavy third-party
    from pydantic_ai import ToolReturn

    if isinstance(result, ToolReturn):
        return ToolReturn(
            return_value=_merge_content(result.return_value, extra),
            content=result.content,
            metadata=result.metadata,
        )
    return tool_return(_merge_content(result, extra))


def _step_batch_id(ctx: "RunContext[None]") -> str:
    """Identify the current model-response step for parallel execution-time calls."""
    run_step = getattr(ctx, "run_step", None)
    if not isinstance(run_step, int) or isinstance(run_step, bool):
        return ""
    run_key = get_current_turn_id() or str(getattr(ctx, "run_id", "") or "")
    return f"step:{run_key}:{run_step}"


def _create_tool_response_payload(result: object) -> dict[str, object]:
    """Build a JSON-serializable ``tool_response`` dict for PostToolUse hooks."""
    content = getattr(result, "return_value", result)
    payload = content if isinstance(content, dict) else {"content": content}
    try:
        json.dumps(payload)
        return payload
    except (TypeError, ValueError):
        return {"content": str(content)}


def _merge_content(content: object, extra: str) -> object:
    """Append ``extra`` to existing tool content while preserving its shape."""
    if content is None or content == "":
        return extra
    if isinstance(content, str):
        return f"{content}\n\n{extra}"
    if isinstance(content, (list, tuple)):
        return [*content, extra]
    return [content, extra]
