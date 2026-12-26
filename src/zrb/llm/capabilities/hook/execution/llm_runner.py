"""Prompt rendering, fork preparation, sandbox boundary, and output parsing for LLM hooks."""

from __future__ import annotations

import json
import logging
from dataclasses import replace
from typing import TYPE_CHECKING

from zrb.llm.capabilities.hook.contracts.interface import HookContext, HookResult
from zrb.llm.capabilities.hook.execution.command_runner import parse_json_object
from zrb.llm.capabilities.hook.execution.hook_deadline import get_hook_deadline
from zrb.llm.capabilities.permission.capability import Capability, tool_capability
from zrb.llm.capabilities.sandbox.policy import SandboxPolicy
from zrb.llm.capabilities.sandbox.state import get_effective_sandbox_policy
from zrb.llm.contracts.shared.tool_resolver import resolved_tool_name

if TYPE_CHECKING:
    from pydantic_ai.models import Model

    from zrb.llm.contracts.shared.request_snapshot import RequestSnapshot


def render_prompt_template(template: str, context: HookContext) -> str:
    """Substitute ``{{field}}`` placeholders from *context*'s scalar fields."""
    for field_name in dir(context):
        if field_name.startswith("_"):
            continue
        field_value = getattr(context, field_name)
        if isinstance(field_value, (str, int, float, bool)):
            placeholder = f"{{{{{field_name}}}}}"
            if placeholder in template:
                template = template.replace(placeholder, str(field_value))
    return template


def find_read_boundary_escape(
    tools: list | None, read_paths: tuple[str, ...]
) -> str | None:
    """Return the first tool that can bypass *read_paths*, or ``None``."""
    if not read_paths:
        return None
    refusing = (Capability.EXECUTE, Capability.DELEGATE, Capability.UNKNOWN)
    for tool in tools or []:
        if tool_capability(tool) in refusing:
            return getattr(tool, "__name__", str(tool))
    return None


def prepare_fork_capability(
    fork: "RequestSnapshot | None",
    resolved_model: "str | Model | None",
    tools: list | None,
    user_prompt: str,
    system_prompt: str,
    kind: str,
    log: logging.Logger,
) -> tuple[list[object], str, str, HookResult | None]:
    """Attach `ForkRequest` and fold *system_prompt* into *user_prompt* when forking."""
    if fork is None:
        return [], user_prompt, system_prompt, None
    # lazy: heavy third-party — pydantic_ai's capability base.
    from zrb.llm.contracts.shared.request_snapshot import (
        ForkRequest,
        describe_fork_mismatch,
    )

    mismatch = describe_fork_mismatch(fork, resolved_model)
    if mismatch is not None:
        log.error(f"Refusing {kind} hook fork: {mismatch}")
        return (
            [],
            user_prompt,
            system_prompt,
            HookResult(success=False, output=f"Cannot fork: {mismatch}"),
        )
    merged_prompt = f"{user_prompt}\n\n{system_prompt}".strip()
    return [ForkRequest(fork, _create_fork_reminder(tools))], merged_prompt, "", None


def prepare_budget_capability() -> list[object]:
    """`HookBudget` for the budget this hook runs under, or none when it has none.

    Only a hook the manager bounds binds a budget (`hook_deadline`); a hook run
    any other way keeps running until its own call returns.
    """
    deadline = get_hook_deadline()
    if deadline is None:
        return []
    # lazy: heavy third-party — pydantic_ai's capability base.
    from zrb.llm.capabilities.hook.execution.hook_budget import HookBudget

    return [HookBudget(deadline)]


def create_hook_sandbox_policy(read_paths: tuple[str, ...]) -> SandboxPolicy | None:
    """Return the sandbox policy enforcing *read_paths*, or ``None`` if empty."""
    if not read_paths:
        return None
    return replace(
        get_effective_sandbox_policy(),
        enabled=True,
        read_paths=tuple(read_paths),
    )


def count_tool_calls(result: object) -> int:
    """Count `ToolCallPart` entries produced by a hook agent run."""
    # lazy: heavy third-party — pydantic_ai's message types.
    from zrb.llm.contracts.types import ToolCallPart

    return sum(
        1
        for message in result.new_messages()  # type: ignore[attr-defined]
        for part in getattr(message, "parts", [])
        if isinstance(part, ToolCallPart)
    )


def parse_hook_output(output: object) -> tuple[str, dict]:
    """Return a hook's answer as ``(text, modifications_dict)``."""
    dumped = getattr(output, "model_dump", None)
    if callable(dumped):
        value = dumped()
        if isinstance(value, dict):
            return json.dumps(value, default=str), value
    text = str(output)
    return text, parse_json_object(text) or {}


def _create_fork_reminder(tools: list | None) -> str:
    names = [name for name in map(resolved_tool_name, tools or []) if name]
    allowed = (
        f"You may call only {', '.join(names)}." if names else "You may call no tool."
    )
    return (
        f"{allowed} Your one task is the one the last user message gives; "
        "answer it and nothing else."
    )
