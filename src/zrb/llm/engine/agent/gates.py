"""Execution gates applied to every wrapped tool call.

Two independent gates sit in front of in-process tool execution, consulted by
the safe-wrappers in ``agent/tool_wrapper.py``:

* :func:`permission_gate` — enforces the *deny* outcome of the active
  ``PermissionPolicy`` (the allow/ask outcomes are handled by the approval
  layer; only deny is expressed here). Reads ``current_agent_mode`` fresh on
  every call (via ``get_effective_policy()``) because a mid-run mode switch
  (e.g. the model calling ``ExitPlanMode``) must take effect for the rest of
  that same run — this is why the policy stays ambient-read rather than
  moving to ``ctx.deps`` the way ``sandbox_gate`` does below.
* :func:`sandbox_gate` — enforces the filesystem sandbox policy by inspecting
  path-like arguments. Unlike the permission policy, the sandbox policy is
  fixed for a run's whole lifetime (nothing mutates it mid-run), so
  ``SafeToolsetWrapper.call_tool`` (the single chokepoint every tool call
  passes through) hands it ``ctx.deps`` — the policy `run_agent` resolved
  once and passed into `agent.run(deps=...)` — instead of a fresh ambient
  read. `ctx` is optional and falls back to the ambient read when omitted,
  for the one other caller (`create_safe_wrapper`'s own defense-in-depth gate
  call, which a guarded tool used outside a toolset wrapper relies on; inside
  one, `wrap_tool(guarded=False)` leaves the gate to the chokepoint above) that
  has no `RunContext` to offer.

Both return a blocked ``ToolReturn`` or ``None``; the default path is unchanged.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

from zrb.config.config import CFG
from zrb.llm.capabilities.permission import (
    DENY,
    Capability,
    get_current_agent_mode,
    get_effective_policy,
)
from zrb.llm.capabilities.permission.policy import PATH_ARG_KEYS
from zrb.llm.capabilities.sandbox import (
    check_read,
    check_write,
    contains_denied_read_root,
    get_effective_sandbox_policy,
)
from zrb.llm.capabilities.sandbox.policy import SandboxPolicy
from zrb.llm.capabilities.tool_call.shell_call import is_sandbox_off
from zrb.llm.contracts.shared.agent_tool_result import tool_return
from zrb.llm.contracts.shared.ambient_state import resolve_worktree_path

if TYPE_CHECKING:
    from pydantic_ai import RunContext, ToolReturn

# Tools whose `pattern` argument is a path fragment (unlike Grep's regex) and
# must be read-checked against deny-read roots.
_GLOB_ARG_TOOLS = frozenset({"Glob", "glob_files"})
# Read tools whose `path` argument defaults to `"."` when omitted, so an
# argument-less call must still be judged against the active working directory.
_DEFAULT_CWD_READ_TOOLS = frozenset(
    {"LS", "Glob", "Grep", "list_files", "glob_files", "search_files"}
)


def permission_gate(
    tool_name: str, capability: Capability, args: dict[str, object]
) -> "ToolReturn | None":
    """Return a blocked ``ToolReturn`` when policy denies the call."""
    policy = get_effective_policy()
    if policy is None:
        return None
    if policy.decide(tool_name, capability, args) != DENY:
        return None
    mode = get_current_agent_mode().value
    return tool_return(
        f"Blocked: '{tool_name}' is not permitted under the current "
        f"permission policy (mode: {mode}). "
        "[SYSTEM SUGGESTION]: this is a read-only / restricted context. "
        "Finish discovery, then call ExitPlanMode (if in plan mode) to "
        "present your plan for approval before making changes.",  # fmt: skip
        blocked=True,
    )


def sandbox_gate(
    tool_name: str,
    capability: Capability,
    args: dict[str, object],
    ctx: "RunContext[None] | None" = None,
) -> "ToolReturn | None":
    """Return a blocked ``ToolReturn`` when the sandbox denies a path."""
    # isinstance, not "is not None": anything that isn't a SandboxPolicy
    # (e.g. a MagicMock's auto-created `.deps`) falls back to the ambient read.
    deps = getattr(ctx, "deps", None)
    policy = deps if isinstance(deps, SandboxPolicy) else get_effective_sandbox_policy()
    if not policy.enabled:
        return None

    def _blocked(reason: str) -> "ToolReturn":
        return tool_return(
            f"Blocked by sandbox policy: {reason}. "
            "[SYSTEM SUGGESTION]: work within the project directory, or "
            "ask the user to extend the sandbox writable paths "
            f"({CFG.ENV_PREFIX}_LLM_SANDBOX_WRITABLE_PATHS) / adjust the deny list "
            f"({CFG.ENV_PREFIX}_LLM_SANDBOX_DENY_READ_PATHS).",
            blocked=True,
        )

    if not policy.allow_escape and is_sandbox_off(args):
        return _blocked(
            "dangerously_skip_sandbox was requested but escaping the sandbox "
            "is disabled in this deployment (LLM_SANDBOX_ALLOW_ESCAPE_ENABLED=false)"
        )

    cap_value = getattr(capability, "value", capability)
    if cap_value == Capability.EXECUTE.value:
        return None
    read_error = _read_argument_error(tool_name, args, policy)
    if read_error is not None:
        return _blocked(read_error)
    if cap_value in (Capability.EDIT.value, Capability.UNKNOWN.value):
        write_error = _write_argument_error(args, policy)
        if write_error is not None:
            return _blocked(write_error)
    return None


def _read_path_targets(tool_name: str, args: dict[str, object]) -> list[str]:
    """Explicit string path arguments, plus implicit ``"."`` for cwd-default readers."""
    values = [
        value for key in PATH_ARG_KEYS if isinstance((value := args.get(key)), str)
    ]
    if not values and tool_name in _DEFAULT_CWD_READ_TOOLS:
        return ["."]
    return values


def _read_argument_error(
    tool_name: str, args: dict[str, object], policy: SandboxPolicy
) -> str | None:
    """Why a read argument of the call is refused, or ``None``.

    Two questions, asked of two key lists. A path argument — and a glob tool's
    `pattern` — may not resolve inside a deny-read root. A path argument may not
    *contain* one either: a recursive reader (`Grep` via ripgrep, `AnalyzeCode`)
    would open that root's files before the per-file check sees their results, so
    the path is refused before the reader runs. That question is about a
    directory a reader sweeps, so a `pattern` is not asked it — a pattern names
    files to match.
    """
    targets = _read_path_targets(tool_name, args)
    for value in targets:
        target = resolve_worktree_path(value)
        error = check_read(target, policy)
        if error is not None:
            return error
    if tool_name in _GLOB_ARG_TOOLS:
        error = _glob_pattern_error(args, policy)
        if error is not None:
            return error
    for value in targets:
        target = resolve_worktree_path(value)
        contained_root = contains_denied_read_root(target, policy)
        if contained_root is not None:
            note = "" if target == value else f" (resolved to '{target}')"
            return (
                f"'{value}'{note} contains the protected directory "
                f"'{contained_root}', which a recursive read would open "
                "before any per-file check; pass a narrower path"
            )
    return None


def _glob_pattern_error(args: dict[str, object], policy: SandboxPolicy) -> str | None:
    """Why a glob pattern is refused, or ``None``.

    The pattern is judged where it lands: joined onto the call's `path` when it
    is relative, and on its own when it is absolute, because an absolute pattern
    replaces the searched directory outright.
    """
    pattern = args.get("pattern")
    if not isinstance(pattern, str) or not pattern:
        return None
    base = args.get("path")
    target = (
        pattern
        if os.path.isabs(pattern)
        else os.path.join(base if isinstance(base, str) else ".", pattern)
    )
    return check_read(resolve_worktree_path(target), policy)


def _write_argument_error(args: dict[str, object], policy: SandboxPolicy) -> str | None:
    """Why a write argument of the call is refused, or ``None``."""
    for key in PATH_ARG_KEYS:
        value = args.get(key)
        if isinstance(value, str):
            error = check_write(resolve_worktree_path(value), policy)
            if error is not None:
                return error
    return None
