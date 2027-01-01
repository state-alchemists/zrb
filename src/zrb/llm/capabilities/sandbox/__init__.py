"""Sandbox: filesystem containment for LLM-initiated tool calls.

``fs_policy`` checks paths for in-process file tools; ``os_sandbox`` wraps
shell subprocesses (Seatbelt on macOS, bubblewrap on Linux). Leaf package:
no ``zrb.llm.engine.agent`` imports.
"""

from __future__ import annotations

from zrb.llm.capabilities.sandbox.fs_policy import (
    check_read,
    check_write,
    contains_denied_read_root,
    is_read_allowed,
)
from zrb.llm.capabilities.sandbox.os_sandbox import (
    ESCAPE_NOTE,
    SandboxUnavailableError,
    create_sandboxed_argv,
    forget_sandbox_capability,
    forget_seatbelt_capability,
    has_private_pid_namespace,
    is_seatbelt_usable,
    is_shell_sandbox_available,
    pinned_shell_containment,
    probe_shell_sandbox,
    resolve_session_containment_state,
    shell_containment_change_line,
    shell_containment_state,
    shell_sandbox_available,
)
from zrb.llm.capabilities.sandbox.policy import (
    DEFAULT_DENY_READ_PATHS,
    SandboxInput,
    SandboxPolicy,
    coerce_sandbox,
    resolve_real,
    resolve_sandbox_policy_from_config,
    resolved_deny_read_roots,
    resolved_workspace_roots,
    resolved_writable_roots,
)
from zrb.llm.capabilities.sandbox.state import (
    current_sandbox_policy,
    get_current_sandbox_policy,
    get_effective_sandbox_policy,
    is_read_allowed_now,
    sandbox_policy,
)

__all__ = [
    "DEFAULT_DENY_READ_PATHS",
    "SandboxInput",
    "SandboxPolicy",
    "coerce_sandbox",
    "resolve_sandbox_policy_from_config",
    "resolved_deny_read_roots",
    "resolved_workspace_roots",
    "resolved_writable_roots",
    "check_read",
    "check_write",
    "contains_denied_read_root",
    "is_read_allowed",
    "resolve_real",
    "ESCAPE_NOTE",
    "SandboxUnavailableError",
    "create_sandboxed_argv",
    "forget_sandbox_capability",
    "forget_seatbelt_capability",
    "has_private_pid_namespace",
    "is_seatbelt_usable",
    "is_shell_sandbox_available",
    "pinned_shell_containment",
    "probe_shell_sandbox",
    "resolve_session_containment_state",
    "shell_containment_change_line",
    "shell_containment_state",
    "shell_sandbox_available",
    "current_sandbox_policy",
    "get_current_sandbox_policy",
    "sandbox_policy",
    "get_effective_sandbox_policy",
    "is_read_allowed_now",
]
