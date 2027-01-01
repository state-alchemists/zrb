"""The one sentence the live context spends on what the sandbox holds.

The status is a probe result, not a setting, so it belongs to the turn it is
rendered in: a line in the system prompt would either go stale as the machine
changes under a running conversation, or force a rewrite that drops the cached
prompt prefix. The live context rides the user turn and is read as authoritative,
so the line is written there — every turn, including the fully contained state.
Silence is not one of the states: in a per-turn block it reads as no information
rather than as safety.
"""

from __future__ import annotations

from zrb.llm.capabilities.sandbox.os_sandbox import shell_containment_state
from zrb.llm.capabilities.sandbox.policy import SandboxPolicy, resolved_writable_roots


def sandbox_status_line(policy: SandboxPolicy) -> str:
    """State what is contained and what is not, in every state, for one turn.

    No wording may name what brought the state here: a probe, an approved launch
    and the mechanism leaving the machine all look the same from inside a turn.
    Only the state itself is known.
    """
    if not policy.enabled:
        return (
            "- Sandbox: none — file writes and shell commands take effect on this "
            "machine directly and are not contained."
        )
    state = shell_containment_state(policy)
    roots = ", ".join(resolved_writable_roots(policy))
    if state == "contained":
        return (
            "- Sandbox: files contained — Write, Edit, RM and MV may only touch "
            f"{roots}; shell commands run inside the same boundary."
        )
    if state == "unverified":
        return (
            "- Sandbox: files contained, shell commands unproven — Write, Edit, RM "
            f"and MV may only touch {roots}. Nothing has shown the wrap works on this "
            "machine yet, so treat a shell command as reaching it directly until a "
            "shell launch verifies it."
        )
    if policy.fallback == "deny":
        # What an uncontained shell call does is the fallback's call, and saying it
        # runs directly under `deny` would be a lie the model then reasons from.
        return (
            "- Sandbox: files contained, shell commands refused — Write, Edit, RM and "
            f"MV may only touch {roots}. No OS-level shell containment is available "
            "here and the fallback is 'deny', so a shell command is refused instead of "
            "being run directly."
        )
    return (
        "- Sandbox: files contained, shell commands not — Write, Edit, RM and MV may "
        f"only touch {roots}. Shell runs commands directly on this machine, outside "
        "that boundary."
    )
