"""The approval cascade for one deferred tool call.

`resolve_approval` runs the non-interactive stages in precedence order, then
asks a human. A permission DENY is also enforced at execution time by
`gates.permission_gate`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from zrb.config.config import CFG
from zrb.llm.capabilities.approval.judge_state import (
    is_shell_judge_auto_approve_enabled,
    is_shell_judge_enabled,
)
from zrb.llm.capabilities.hook.manager import HookManager
from zrb.llm.capabilities.permission import ASK, DENY
from zrb.llm.capabilities.tool_call.always_approve import (
    is_always_auto_approve,
    is_default_auto_approve,
)
from zrb.llm.capabilities.tool_call.handler import ToolCallHandler
from zrb.llm.capabilities.tool_call.judge_note import (
    record_judge_note,
    remove_judge_note,
)
from zrb.llm.capabilities.tool_call.shell_call import (
    is_sandbox_off,
    shell_command,
    shell_command_args,
)
from zrb.llm.contracts.shared.ambient_state import get_interactive_mode
from zrb.llm.contracts.util.tool_args import parse_tool_args
from zrb.llm.engine.agent.run.approval_prompt import (
    announce_permission_resolved,
    apply_permission_request_hook,
    confirm_via_cli,
    request_via_approval_channel,
)
from zrb.llm.engine.agent.run.hard_asks import is_mcp_config_write
from zrb.llm.engine.agent.shell_judge import judge_or_unknown

if TYPE_CHECKING:
    from pydantic_ai import ToolApproved, ToolDenied
    from pydantic_ai.messages import ToolCallPart

    from zrb.llm.capabilities.approval.any_approval_channel import AnyApprovalChannel
    from zrb.llm.contracts.shared.agent_state import AnyToolConfirmation
    from zrb.llm.engine.agent.shell_judge import ShellVerdict
    from zrb.llm.presentation.ui.any_ui import AnyUI


async def resolve_approval(
    call: "ToolCallPart",
    ui: AnyUI,
    effective_tool_confirmation: AnyToolConfirmation,
    approval_channel: "AnyApprovalChannel | None",
    hook_manager: "HookManager | None" = None,
    force_ask: bool = False,
) -> "ToolApproved | ToolDenied":
    """Run the approval cascade for a single deferred call."""
    verdict = await _try_auto_resolve_approval(
        call, ui, effective_tool_confirmation, force_ask
    )
    if verdict is not None:
        return verdict
    return await _prompt_for_approval(
        call, ui, effective_tool_confirmation, approval_channel, hook_manager
    )


async def _try_auto_resolve_approval(
    call: "ToolCallPart",
    ui: AnyUI,
    effective_tool_confirmation: AnyToolConfirmation,
    force_ask: bool,
) -> "ToolApproved | ToolDenied | None":
    """Evaluate non-interactive stages (0 through 3b) in precedence order."""
    verdict = _approve_always_auto_approve_tools(call)
    if verdict is not None:
        return verdict

    mcp_config_write = _is_mcp_config_write(call)
    verdict = await _apply_tool_policies(
        call, ui, effective_tool_confirmation, force_ask
    )
    if verdict is not None:
        return verdict

    policy_decision, verdict = _apply_permission_policy(call, force_ask)
    if mcp_config_write and policy_decision != DENY:
        policy_decision, verdict = ASK, None
    if verdict is not None:
        return verdict

    for stage in (
        _resolve_non_interactive_ask,
        _approve_by_default,
        _approve_via_yolo,
    ):
        verdict = stage(call, policy_decision, force_ask)
        if verdict is not None:
            return verdict

    return await apply_shell_judge(call, policy_decision, force_ask)


async def _prompt_for_approval(
    call: "ToolCallPart",
    ui: AnyUI,
    effective_tool_confirmation: AnyToolConfirmation,
    approval_channel: "AnyApprovalChannel | None",
    hook_manager: "HookManager | None",
) -> "ToolApproved | ToolDenied":
    """Run PermissionRequest hook, approval channel, or CLI prompt (stages 4–6)."""
    verdict = await apply_permission_request_hook(call, hook_manager)
    if verdict is not None:
        return verdict

    if approval_channel is not None:
        verdict = await request_via_approval_channel(call, approval_channel)
        await announce_permission_resolved(call, verdict, hook_manager)
        return verdict

    verdict = await confirm_via_cli(call, ui, effective_tool_confirmation)
    if verdict is None:
        # lazy: heavy third-party
        from pydantic_ai import ToolDenied

        verdict = ToolDenied(
            "Policy requires approval but no approval mechanism is configured"
        )
    await announce_permission_resolved(call, verdict, hook_manager)
    return verdict


def _approve_always_auto_approve_tools(call: "ToolCallPart") -> "ToolApproved | None":
    """Priority 0: tools that are the user interaction (e.g. `AskUserQuestion`)."""
    if not is_always_auto_approve(call.tool_name):
        return None
    # lazy: heavy third-party
    from pydantic_ai import ToolApproved

    return ToolApproved()


async def _apply_tool_policies(
    call: "ToolCallPart",
    ui,
    effective_tool_confirmation: AnyToolConfirmation,
    force_ask: bool,
) -> "ToolApproved | ToolDenied | None":
    """Priority 1: tool policies, from a `ToolCallHandler` or a UI method bound to one.

    An approval here speaks for an ordinary call. A write to the MCP loader's
    config is a hard ASK (ADR-0058), so that approval is dropped and the cascade
    below asks a human; a denial still stands, because refusing is always safe.
    Without this, an approval would write the config with nobody asked.
    """
    handler = None
    if isinstance(effective_tool_confirmation, ToolCallHandler):
        handler = effective_tool_confirmation
    elif (bound := getattr(effective_tool_confirmation, "__self__", None)) is not None:
        handler = getattr(bound, "tool_call_handler", None)
    if not isinstance(handler, ToolCallHandler):
        return None
    policy_result = await handler.check_policies(ui, call)
    if policy_result is None:
        return None
    # lazy: heavy third-party
    from pydantic_ai import ToolDenied

    if _is_mcp_config_write(call) and not isinstance(policy_result, ToolDenied):
        return None
    if not force_ask or isinstance(policy_result, ToolDenied):
        return policy_result
    return None


def _apply_permission_policy(
    call: "ToolCallPart", force_ask: bool
) -> "tuple[str | None, ToolApproved | ToolDenied | None]":
    """Priority 2: the permission ruleset.

    Returns the raw decision too: an ASK stops YOLO further down.
    """
    # lazy: tests patch zrb.llm.capabilities.permission.get_effective_policy; hoisting bypasses the mock
    from zrb.llm.capabilities.permission import (
        ALLOW,
        DENY,
        get_effective_policy,
    )
    from zrb.llm.capabilities.permission.observability import record_policy_decision
    from zrb.llm.engine.agent.run.tool_capabilities import get_tool_capability

    policy = get_effective_policy()
    if policy is None:
        record_policy_decision(
            layer="permission", decision="none", tool_name=call.tool_name
        )
        return None, None
    # By name, never from the call part: a deferred `ToolCallPart` carries no
    # capability tag, so asking the part answers UNKNOWN and a capability-keyed
    # rule (`edit:ask`) silently falls through to a later `*:allow`.
    decision = policy.decide(
        call.tool_name, get_tool_capability(call.tool_name), parse_tool_args(call) or {}
    )
    record_policy_decision(
        layer="permission", decision=str(decision), tool_name=call.tool_name
    )
    if decision == ALLOW and not force_ask:
        # lazy: heavy third-party
        from pydantic_ai import ToolApproved

        return decision, ToolApproved()
    if decision == DENY:
        # lazy: heavy third-party
        from pydantic_ai import ToolDenied

        return decision, ToolDenied("Blocked by permission policy")
    return decision, None


def _resolve_non_interactive_ask(
    call: "ToolCallPart", policy_decision: str | None, force_ask: bool
) -> "ToolApproved | ToolDenied | None":
    """Priority 2b: settle a hard ASK when non-interactive.

    Otherwise it would block forever on the stdin prompt. `ExitPlanMode` is
    approved (nobody reads the plan); anything else is denied.
    """
    if not (policy_decision == ASK or force_ask) or get_interactive_mode():
        return None
    # lazy: heavy third-party
    from pydantic_ai import ToolApproved, ToolDenied

    if call.tool_name == "ExitPlanMode":
        return ToolApproved()
    return ToolDenied(
        "Non-interactive mode: approval-gated tool blocked (no user to "
        "confirm). Re-run with --interactive true to approve interactively."
    )


def _approve_by_default(
    call: "ToolCallPart", policy_decision: str | None, force_ask: bool
) -> "ToolApproved | None":
    """Priority 2c: the harness's bounded tools, approved unless a rule says otherwise.

    Below the permission policy on purpose: a user's `ask` is still a hard ask
    and a PreToolUse `ask` still forces the prompt, so this removes a prompt
    nobody wanted rather than a decision somebody made. Above YOLO because it
    removes the prompt a careful user answers by hand every turn.
    """
    if force_ask or policy_decision == ASK:
        return None
    args = parse_tool_args(call)
    if not is_default_auto_approve(
        call.tool_name, args if isinstance(args, dict) else None
    ):
        return None
    # The same invariant the tool policies keep: a request to leave the sandbox
    # is a request for a human, however ordinary the tool is.
    if isinstance(args, dict) and is_sandbox_off(args):
        return None
    # lazy: heavy third-party
    from pydantic_ai import ToolApproved

    return ToolApproved()


def _approve_via_yolo(
    call: "ToolCallPart", policy_decision: str | None, force_ask: bool
) -> "ToolApproved | None":
    """Priority 3: YOLO auto-approval; never overrides a policy or hook ASK.

    Nor a request to leave the sandbox: the escape hatch is never auto-approved
    (ADR-0064). The arguments are needed here for that one question — a `Shell`
    call carrying `dangerously_skip_sandbox` is a human's decision however
    ordinary the command looks.
    """
    # lazy: tests patch zrb.llm.contracts.shared.agent_state.get_current_yolo; hoisting bypasses the mock
    from zrb.llm.contracts.shared.agent_state import get_current_yolo

    if get_current_yolo() is not True or policy_decision == ASK or force_ask:
        return None
    args = parse_tool_args(call)
    if isinstance(args, dict) and is_sandbox_off(args):
        return None
    # lazy: heavy third-party
    from pydantic_ai import ToolApproved

    return ToolApproved()


def _is_mcp_config_write(call: "ToolCallPart") -> bool:
    """Priority 2a: whether *call* would write the file the MCP loader reads.

    A hard ASK rather than a DENY, because the file is a normal part of a user's
    workspace: they may well mean to edit it, and only they can say. The
    predicate is shared, because the skip decision asks it *before* a call is
    deferred and this asks it after — a guard on only one of the two paths lets
    the other approve the write first (ADR-0058).
    """
    args = parse_tool_args(call)
    return isinstance(args, dict) and is_mcp_config_write(call.tool_name, args)


async def apply_shell_judge(
    call: "ToolCallPart", policy_decision: str | None, force_ask: bool
) -> "ToolApproved | None":
    """Priority 3b: one model's opinion on a shell command, and nothing more.

    It sits above the `PermissionRequest` hook rather than below it, because
    that hook's own contract is "fires now that the call will prompt": a hook
    that announces a prompt — the speech feature reads it aloud — must not be
    told about one a `safe` verdict is about to remove.

    It can approve a command the judge calls `safe`, and only when
    `LLM_SHELL_JUDGE_AUTO_APPROVE_ENABLED` is on, no rule of the user's said
    ask, no hook forced the ask, and the call is not asking to leave the
    sandbox. Otherwise it records one line for the prompt, so whoever answers
    sees what the judge saw.

    A judge that failed records `unknown`, which is not safe: the prompt is
    still asked, now saying the command went unjudged.
    """
    if not is_shell_judge_enabled():
        return None
    args = shell_command_args(call)
    if args is None:
        return None
    # A request to leave the sandbox is a request for a human, however ordinary
    # the command is: `ls /etc` with `dangerously_skip_sandbox` is not "safe".
    sandbox_off = is_sandbox_off(args)
    verdict = await judge_or_unknown(
        shell_command(args),
        cwd=str(args.get("cwd") or ""),
        sandbox_off=sandbox_off,
    )
    if _should_skip_prompt(verdict, sandbox_off, policy_decision, force_ask):
        CFG.LOGGER.debug(f"Shell judge approved a call: {verdict.reason}")
        remove_judge_note(call.tool_call_id)
        # lazy: heavy third-party
        from pydantic_ai import ToolApproved

        return ToolApproved()
    record_judge_note(call.tool_call_id, verdict.level, verdict.reason, verdict.facts)
    return None


def _should_skip_prompt(
    verdict: "ShellVerdict",
    sandbox_off: bool,
    policy_decision: str | None,
    force_ask: bool,
) -> bool:
    return (
        verdict.is_safe
        and not sandbox_off
        and is_shell_judge_auto_approve_enabled()
        and not force_ask
        and policy_decision != ASK
    )
