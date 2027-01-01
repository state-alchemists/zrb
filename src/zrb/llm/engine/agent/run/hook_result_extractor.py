"""Reading a hook's answer out of what the hook executor collected.

Each `extract_*` takes the results of one event's hooks and answers the question
that event asks — block or carry on, allow or deny, a rewritten tool input or
output, context to add. Running the hooks is `capabilities/hook/execution`'s.
"""

from __future__ import annotations

from dataclasses import dataclass

from zrb.llm.capabilities.hook.execution.executor import HookExecutionResult


def extract_system_message(hook_results: list[HookExecutionResult]) -> str | None:
    """Extract the first systemMessage from hook results, if any.

    Claude Code hooks can return systemMessage to inject context into the
    conversation. Returns the first one found, or None if no hook set one.
    """
    for result in hook_results:
        if result.system_message:
            return result.system_message
    return None


def extract_replace_response(hook_results: list[HookExecutionResult]) -> bool:
    """Extract the replaceResponse flag from hook results.

    True if any hook returns replaceResponse=True — the extended session's
    response should then replace the original one. False (the default) keeps
    the original response.
    """
    for result in hook_results:
        if result.replace_response:
            return True
    return False


def extract_additional_context(hook_results: list[HookExecutionResult]) -> str | None:
    """Extract the first additionalContext from hook results, if any.

    Claude Code hooks can return additionalContext to prepend context to the
    conversation, either at the top level or (the canonical Claude shape) nested
    inside ``hookSpecificOutput``. Both are checked. Returns the first one
    found, or None if no hook set one.
    """
    for result in hook_results:
        context = result.additional_context or _hook_specific(result).get(
            "additionalContext"
        )
        if context:
            return context
    return None


@dataclass
class BlockDecision:
    """A hook's blocking decision for turn-level events (UserPromptSubmit, Stop)."""

    blocked: bool = False
    reason: str | None = None
    additional_context: str | None = None


def extract_block_decision(hook_results: list[HookExecutionResult]) -> BlockDecision:
    """Return the first block decision and preserve non-blocking context."""
    additional_context: str | None = None
    for result in hook_results:
        hso = _hook_specific(result)
        if result.blocked or result.decision == "block":
            reason = (
                result.reason
                or hso.get("reason")
                or result.message
                or "Blocked by hook"
            )
            return BlockDecision(
                blocked=True,
                reason=reason,
                additional_context=result.additional_context
                or hso.get("additionalContext"),
            )
        if additional_context is None:
            additional_context = result.additional_context or hso.get(
                "additionalContext"
            )
    return BlockDecision(blocked=False, additional_context=additional_context)


@dataclass
class ContinueDecision:
    """A hook's request to halt all processing via ``continue: false``."""

    stop: bool = False
    reason: str | None = None


def extract_continue_decision(
    hook_results: list[HookExecutionResult],
) -> ContinueDecision:
    """Return the first unconditional halt requested by ``continue: false``."""
    for result in hook_results:
        if not result.continue_execution:
            stop_reason = (result.data or {}).get("stopReason")
            reason = (
                (stop_reason if isinstance(stop_reason, str) else None)
                or result.reason
                or "Stopped by hook (continue=false)"
            )
            return ContinueDecision(stop=True, reason=reason)
    return ContinueDecision()


def extract_permission_decision(
    hook_results: list[HookExecutionResult],
) -> str | None:
    """Return the first nested or flat ``allow``/``deny`` decision."""
    for result in hook_results:
        hso = _hook_specific(result)
        decision = hso.get("decision")
        if isinstance(decision, dict) and decision.get("behavior") in (
            "allow",
            "deny",
        ):
            return decision["behavior"]
        permission = hso.get("permissionDecision") or result.permission_decision
        if permission in ("allow", "deny"):
            return permission
    return None


@dataclass
class PreToolDecision:
    """A PreToolUse hook's decision over a single tool call."""

    deny: bool = False
    allow: bool = False
    force_prompt: bool = False
    reason: str | None = None
    updated_input: dict | None = None
    additional_context: str | None = None


class _PreToolScan:
    """What a PreToolUse chain has said so far, while the scan goes on.

    The permissive answer is remembered rather than returned: a deny later in the
    chain is final and must still win, so only the end of the chain can settle it.
    Among allow and ask the first hook in priority order decides, as before.
    """

    def __init__(self) -> None:
        self.updated_input: dict | None = None
        self.additional_context: str | None = None
        self.permissive: str | None = None
        self.permissive_reason: str | None = None

    def absorb(self, result: HookExecutionResult) -> PreToolDecision | None:
        """Take one hook's result; return a deny, or None to keep scanning."""
        hso = _hook_specific(result)
        permission = hso.get("permissionDecision") or result.permission_decision
        reason = _pre_tool_reason(result, hso)
        if result.blocked or result.decision == "block" or permission == "deny":
            return PreToolDecision(
                deny=True,
                reason=reason or "Blocked by PreToolUse hook",
                updated_input=self.updated_input,
            )
        self._absorb_input(hso, result)
        if self.additional_context is None:
            self.additional_context = result.additional_context or hso.get(
                "additionalContext"
            )
        # "defer" (or any unrecognized value) is no opinion: keep scanning,
        # then fall through to the normal approval flow.
        if permission in ("ask", "allow") and self.permissive is None:
            self.permissive = permission
            self.permissive_reason = reason
        return None

    def decision(self) -> PreToolDecision:
        """The decision the chain as a whole supports, once nothing denied."""
        if self.permissive is None:
            return PreToolDecision(
                updated_input=self.updated_input,
                additional_context=self.additional_context,
            )
        return PreToolDecision(
            force_prompt=self.permissive == "ask",
            allow=self.permissive == "allow",
            reason=self.permissive_reason,
            updated_input=self.updated_input,
            additional_context=self.additional_context,
        )

    def _absorb_input(
        self, hso: dict[str, object], result: HookExecutionResult
    ) -> None:
        new_input = hso.get("updatedInput")
        if new_input is None:
            new_input = result.updated_input
        # `None` means the hook left the input alone; `{}` is a decision to send
        # the call with no arguments at all, so presence is what is tested.
        if isinstance(new_input, dict) and self.updated_input is None:
            self.updated_input = new_input


def extract_pre_tool_decision(
    hook_results: list[HookExecutionResult],
) -> PreToolDecision:
    """Interpret PreToolUse decisions, including input rewrites and context."""
    scan = _PreToolScan()
    for result in hook_results:
        deny = scan.absorb(result)
        if deny is not None:
            return deny
    return scan.decision()


@dataclass
class PostToolDecision:
    """A PostToolUse hook's decision over a completed tool call."""

    block: bool = False
    reason: str | None = None
    updated_output: str | None = None
    additional_context: str | None = None


def extract_post_tool_decision(
    hook_results: list[HookExecutionResult],
) -> PostToolDecision:
    """Interpret PostToolUse blocks, output replacements, and context."""
    updated_output: str | None = None
    additional_context: str | None = None
    for result in hook_results:
        hso = _hook_specific(result)
        if result.blocked or result.decision == "block":
            return PostToolDecision(
                block=True,
                reason=result.reason
                or hso.get("reason")
                or "Blocked by PostToolUse hook",
            )
        new_output = hso.get("updatedToolOutput")
        if new_output is not None and updated_output is None:
            updated_output = new_output
        if additional_context is None:
            additional_context = result.additional_context or hso.get(
                "additionalContext"
            )
    return PostToolDecision(
        updated_output=updated_output, additional_context=additional_context
    )


def _hook_specific(result: HookExecutionResult) -> dict:
    """Return the result's hookSpecificOutput dict (Claude nests fields here)."""
    return result.hook_specific_output or {}


def _pre_tool_reason(result: HookExecutionResult, hso: dict) -> str | None:
    """The most specific reason a PreToolUse hook gave, if any."""
    return (
        hso.get("permissionDecisionReason")
        or result.permission_decision_reason
        or result.reason
        or hso.get("reason")
    )
