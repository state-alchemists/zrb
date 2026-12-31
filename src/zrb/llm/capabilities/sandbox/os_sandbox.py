"""OS-level sandbox dispatch for subprocesses.

macOS uses ``sandbox-exec`` (``seatbelt``), Linux uses ``bwrap`` when
installed. Elsewhere the policy's ``fallback`` decides: ``"warn"`` runs
unsandboxed with a visible warning, ``"deny"`` raises
:class:`SandboxUnavailableError`.
"""

from __future__ import annotations

import platform
import shutil

from zrb.config.config import CFG
from zrb.llm.capabilities.permission.observability import record_policy_decision
from zrb.llm.capabilities.sandbox.bwrap import create_bwrap_argv
from zrb.llm.capabilities.sandbox.policy import SandboxPolicy
from zrb.llm.capabilities.sandbox.seatbelt import create_sbpl

ESCAPE_NOTE = "[NOTE] executed outside the sandbox (dangerously_skip_sandbox=true)"

# Reasons already reported to the human. A machine with no OS mechanism says so
# once per run instead of prefixing every command's output with the same line;
# the system prompt states the same fact on every turn, for the model.
_WARNED_FALLBACKS: set[str] = set()


def forget_fallback_warnings() -> None:
    """Report the next unavailable sandbox again.

    For a process that runs more than one scenario — the test suite does — where
    "once per run" would otherwise hide the note from every case after the first.
    """
    _WARNED_FALLBACKS.clear()


class SandboxUnavailableError(Exception):
    """No OS sandbox mechanism is available and the policy demands one."""


def format_sandbox_denied_message(e: SandboxUnavailableError) -> str:
    """Model-facing refusal text for a `fallback="deny"` sandbox error."""
    return (
        f"Command refused by sandbox policy: {e}. "
        "[SYSTEM SUGGESTION]: this deployment requires OS-level sandboxing "
        f"for shell commands ({CFG.ENV_PREFIX}_LLM_SANDBOX_FALLBACK=deny)."
    )


def create_sandboxed_argv(
    argv: list[str],
    policy: SandboxPolicy,
    skip: bool = False,
) -> tuple[list[str], str | None]:
    """Prefix ``argv`` with the platform sandbox per ``policy``.

    Returns ``(argv, note)`` for ``create_subprocess_exec``; ``note`` is an
    optional escape notice or fallback warning to prepend to tool output.

    Raises :class:`SandboxUnavailableError` when no mechanism exists and
    ``policy.fallback == "deny"``, or when an escape is requested while
    ``policy.allow_escape`` is off.
    """
    plain = list(argv)
    if not policy.enabled:
        record_policy_decision(layer="sandbox", decision="disabled")
        return plain, None
    if skip:
        if not policy.allow_escape:
            # The sandbox gate blocks this earlier; defense-in-depth here.
            record_policy_decision(
                layer="sandbox", decision="deny", reason="escape_disabled"
            )
            raise SandboxUnavailableError(
                "dangerously_skip_sandbox requested but escaping the sandbox "
                "is disabled (LLM_SANDBOX_ALLOW_ESCAPE_ENABLED=false)"
            )
        record_policy_decision(layer="sandbox", decision="escape")
        return plain, ESCAPE_NOTE

    return _wrap_for_platform(plain, policy)


def has_private_pid_namespace(policy: SandboxPolicy, skip: bool = False) -> bool:
    """Whether the shell will run in bwrap's private PID namespace.

    True exactly when :func:`create_sandboxed_argv` selects the Linux bwrap
    wrapper: the sandbox is on, bwrap is installed, and no escape was asked
    for. The namespace is what the read-only root and the deny-read masks rest
    on, and it also hides host PIDs — so a background start keeps its command
    alive through a holder, and a timeout adopts the process group instead of
    reporting a PID it cannot name.
    """
    if skip or not policy.enabled:
        return False
    if platform.system() != "Linux":
        return False
    return shutil.which("bwrap") is not None


def is_shell_sandbox_available(policy: SandboxPolicy) -> bool:
    """Whether a spawned command would be wrapped right now.

    Asks :func:`_wrap_for_platform`'s question before anything is spawned: the
    sandbox is on, and the platform's own mechanism (``sandbox-exec`` on
    Darwin, ``bwrap`` on Linux) is on PATH. False on every other platform,
    where there is no mechanism to find.
    """
    if not policy.enabled:
        return False
    system = platform.system()
    if system == "Darwin":
        return shutil.which("sandbox-exec") is not None
    if system == "Linux":
        return shutil.which("bwrap") is not None
    return False


# The prompt-side spelling of the question above (ADR-0034 names `-> bool`
# functions as questions; this alias keeps the shorter name for callers).
shell_sandbox_available = is_shell_sandbox_available


def _wrap_for_platform(
    plain: list[str], policy: SandboxPolicy
) -> tuple[list[str], str | None]:
    system = platform.system()
    if system == "Darwin":
        return _wrap_with_seatbelt(plain, policy)
    if system == "Linux":
        return _wrap_with_bwrap(plain, policy)
    return _fallback(plain, policy, f"no OS sandbox mechanism exists on {system}")


def _wrap_with_seatbelt(
    plain: list[str], policy: SandboxPolicy
) -> tuple[list[str], str | None]:
    sandbox_exec = shutil.which("sandbox-exec")
    if not sandbox_exec:
        return _fallback(plain, policy, "sandbox-exec not found")
    try:
        profile = create_sbpl(policy)
    except ValueError as e:
        return _fallback(plain, policy, f"cannot generate sandbox profile: {e}")
    return [sandbox_exec, "-p", profile, *plain], None


def _wrap_with_bwrap(
    plain: list[str], policy: SandboxPolicy
) -> tuple[list[str], str | None]:
    bwrap = shutil.which("bwrap")
    if not bwrap:
        return _fallback(plain, policy, "bwrap (bubblewrap) is not installed")
    return [*create_bwrap_argv(bwrap, policy), *plain], None


def _fallback(
    plain: list[str], policy: SandboxPolicy, reason: str
) -> tuple[list[str], str | None]:
    """Run ``plain`` unwrapped, warning the human once per run."""
    if policy.fallback == "deny":
        record_policy_decision(
            layer="sandbox", decision="deny", reason=reason, fallback="deny"
        )
        raise SandboxUnavailableError(reason)
    record_policy_decision(
        layer="sandbox", decision="fallback", reason=reason, fallback="warn"
    )
    if reason in _WARNED_FALLBACKS:
        return plain, None
    _WARNED_FALLBACKS.add(reason)
    return plain, (
        f"[WARNING] sandbox unavailable ({reason}); "
        "the command ran WITHOUT OS-level isolation "
        "(reported once per run of zrb)"
    )
