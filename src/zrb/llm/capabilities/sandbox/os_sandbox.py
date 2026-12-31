"""OS-level sandbox dispatch for subprocesses.

macOS uses ``sandbox-exec`` (``seatbelt``), Linux uses ``bwrap`` when
installed. Elsewhere the policy's ``fallback`` decides: ``"warn"`` runs
unsandboxed with a visible warning, ``"deny"`` raises
:class:`SandboxUnavailableError`.
"""

from __future__ import annotations

import platform
import shutil
import subprocess

from zrb.config.config import CFG
from zrb.llm.capabilities.permission.observability import record_policy_decision
from zrb.llm.capabilities.sandbox.bwrap import create_bwrap_argv
from zrb.llm.capabilities.sandbox.policy import SandboxPolicy
from zrb.llm.capabilities.sandbox.seatbelt import create_sbpl
from zrb.llm.contracts.shared.ambient_state import get_current_chat_session_id

ESCAPE_NOTE = "[NOTE] executed outside the sandbox (dangerously_skip_sandbox=true)"

# Reasons already reported to this session. A machine with no OS mechanism says
# so once per session instead of prefixing every command's output with the same
# line; the system prompt states the same fact on every turn, for the model, and
# a new session hears it again.
# Which reasons this session has already been warned about. Deliberately bounded:
# a different session replaces both, so a long-running server remembers the
# current conversation rather than every session id it has ever served.
_WARNED_SESSION: str | None = None
_WARNED_REASONS: set[str] = set()

# Whether each bwrap path could start a sandbox here. Keyed by path, filled once
# per process: the answer depends on the kernel and the container, not on the
# command about to run.
_BWRAP_USABLE: dict[str, bool] = {}


def forget_fallback_warnings() -> None:
    """Report the next unavailable sandbox again.

    For a process that runs more than one scenario — the test suite does — where
    "once per session" would otherwise hide the note from every case after the
    first.
    """
    global _WARNED_SESSION, _WARNED_REASONS
    _WARNED_SESSION, _WARNED_REASONS = None, set()


def forget_bwrap_capability() -> None:
    """Probe bwrap again on the next question, for a process whose environment changed."""
    _BWRAP_USABLE.clear()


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
    return is_bwrap_usable()


def is_shell_sandbox_available(policy: SandboxPolicy) -> bool:
    """Whether a spawned command would be wrapped right now.

    True unless this machine is known to have no working mechanism. A present
    ``bwrap`` that no launch has tried yet counts as available;
    :func:`shell_containment_state` is what says whether the prompt may call it
    contained.
    """
    return shell_containment_state(policy) != "uncontained"


def shell_containment_state(policy: SandboxPolicy) -> str:
    """How much the shell wrap is known to contain, without executing anything.

    ``"contained"`` once a launch has proven the mechanism works here,
    ``"uncontained"`` when there is none or a probe has said it cannot start
    one, and ``"unverified"`` when a mechanism is present and no launch has
    tried it yet.

    The prompt asks this on every turn, so it reads only what earlier launches
    left behind. Executing whatever PATH resolves while rendering the prompt
    would run an unvetted binary before any tool call was approved, which is
    what :func:`is_bwrap_usable` at the launch exists to avoid.
    """
    if not policy.enabled:
        return "uncontained"
    system = platform.system()
    if system == "Darwin":
        # `sandbox-exec` ships with the system and needs no proof to be used.
        return "contained" if shutil.which("sandbox-exec") else "uncontained"
    if system != "Linux":
        return "uncontained"
    bwrap = shutil.which("bwrap")
    if bwrap is None:
        return "uncontained"
    verdict = _BWRAP_USABLE.get(bwrap)
    if verdict is None:
        return "unverified"
    return "contained" if verdict else "uncontained"


# The prompt-side spelling of the question above (ADR-0034 names `-> bool`
# functions as questions; this alias keeps the shorter name for callers).
shell_sandbox_available = is_shell_sandbox_available


def _can_bwrap_start(bwrap: str) -> bool:
    """Whether *bwrap* can start a sandbox here, probed once per path.

    Installed is not usable: a container, or a distribution with unprivileged
    user namespaces turned off, has the binary and every launch dies with
    "Creating new namespace failed: Operation not permitted". The probe runs the
    same flags the real wrapper uses against `true`, so a machine that cannot
    sandbox takes the configured fallback instead of failing every command.
    """
    cached = _BWRAP_USABLE.get(bwrap)
    if cached is not None:
        return cached
    probe = [
        bwrap,
        "--die-with-parent",
        "--ro-bind",
        "/",
        "/",
        "--dev-bind",
        "/dev",
        "/dev",
        "--unshare-pid",
        "--proc",
        "/proc",
        "--",
        "true",
    ]
    try:
        done = subprocess.run(probe, capture_output=True, timeout=10)
        usable = done.returncode == 0
    except (OSError, subprocess.SubprocessError):
        usable = False
    _BWRAP_USABLE[bwrap] = usable
    return usable


def is_bwrap_usable(bwrap: str | None = None) -> bool:
    """Whether this machine's bwrap — or *bwrap*, if given — can start a sandbox.

    *bwrap* lets a caller that already resolved the path ask about that path
    rather than resolving it again.
    """
    path = bwrap if bwrap is not None else shutil.which("bwrap")
    return path is not None and _can_bwrap_start(path)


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
    if not is_bwrap_usable(bwrap):
        return _fallback(
            plain, policy, "bwrap cannot create the namespaces it needs here"
        )
    return [*create_bwrap_argv(bwrap, policy), *plain], None


def _fallback(
    plain: list[str], policy: SandboxPolicy, reason: str
) -> tuple[list[str], str | None]:
    """Run ``plain`` unwrapped, warning this session once per reason."""
    if policy.fallback == "deny":
        record_policy_decision(
            layer="sandbox", decision="deny", reason=reason, fallback="deny"
        )
        raise SandboxUnavailableError(reason)
    record_policy_decision(
        layer="sandbox", decision="fallback", reason=reason, fallback="warn"
    )
    global _WARNED_SESSION, _WARNED_REASONS
    session = get_current_chat_session_id() or ""
    if session != _WARNED_SESSION:
        _WARNED_SESSION, _WARNED_REASONS = session, set()
    if reason in _WARNED_REASONS:
        return plain, None
    _WARNED_REASONS.add(reason)
    return plain, (
        f"[WARNING] sandbox unavailable ({reason}); "
        "the command ran WITHOUT OS-level isolation "
        "(reported once per session)"
    )
