"""OS-level sandbox dispatch for subprocesses.

macOS uses ``sandbox-exec`` (``seatbelt``), Linux uses ``bwrap`` when
installed. Elsewhere the policy's ``fallback`` decides: ``"warn"`` runs
unsandboxed with a visible warning, ``"deny"`` raises
:class:`SandboxUnavailableError`.
"""

from __future__ import annotations

import os
import platform
import shutil
import stat
import subprocess
import threading
from collections import OrderedDict
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from zrb.config.config import CFG
from zrb.llm.capabilities.permission.observability import record_policy_decision
from zrb.llm.capabilities.sandbox.bwrap import create_bwrap_argv
from zrb.llm.capabilities.sandbox.policy import SandboxPolicy
from zrb.llm.capabilities.sandbox.seatbelt import create_sbpl
from zrb.llm.contracts.shared.agent_state import get_current_agent_run_scope
from zrb.llm.contracts.shared.ambient_state import get_current_chat_session_id
from zrb.util.contextvar_scope import scoped

ESCAPE_NOTE = "[NOTE] executed outside the sandbox (dangerously_skip_sandbox=true)"

# Maximum distinct sessions remembered for once-per-session fallback warnings
# and per-conversation pinned containment states. Bounded LRU so concurrent
# sessions do not evict each other while a long-running server stays bounded.
_MAX_WARNED_SESSIONS = 64
_WARNED_SESSIONS: OrderedDict[str, set[str]] = OrderedDict()
_PINNED_CONTAINMENT: OrderedDict[str, tuple[bool, str]] = OrderedDict()
# The containment state each conversation's live context has already been told
# about, so a change is reported once rather than every turn after it.
_REPORTED_CONTAINMENT: OrderedDict[str, str] = OrderedDict()

# Per-turn pinned containment state bound around system-prompt rendering so a
# conversation's system prompt stays byte-identical across turns (preserving
# prompt prefix caching).
_pinned_shell_containment: ContextVar[str | None] = ContextVar(
    "_pinned_shell_containment", default=None
)

# Trusted system directories eligible for Turn-1 auto-probing before any tool
# call is approved. Binaries resolved from cwd, home, temp, or arbitrary PATH
# entries are never executed during prompt setup.
_TRUSTED_SANDBOX_DIRS: tuple[str, ...] = (
    "/usr/bin",
    "/bin",
    "/usr/sbin",
    "/sbin",
    "/usr/local/bin",
    "/opt/homebrew/bin",
)

# Whether each platform binary could start a sandbox here. Keyed by path, filled
# once per process: the answer depends on the host/container environment, not on
# the command about to run.
_BWRAP_USABLE: dict[str, bool] = {}
_SEATBELT_USABLE: dict[str, bool] = {}

_STATE_LOCK = threading.Lock()


def forget_fallback_warnings() -> None:
    """Report the next unavailable sandbox again.

    For a process that runs more than one scenario — the test suite does — where
    "once per session" would otherwise hide the note from every case after the
    first.
    """
    with _STATE_LOCK:
        _WARNED_SESSIONS.clear()


def forget_bwrap_capability() -> None:
    """Probe bwrap again on the next question, for a process whose environment changed."""
    with _STATE_LOCK:
        _BWRAP_USABLE.clear()


def forget_seatbelt_capability() -> None:
    """Probe sandbox-exec again on the next question, for a changed environment."""
    with _STATE_LOCK:
        _SEATBELT_USABLE.clear()


def forget_sandbox_capability() -> None:
    """Probe all OS sandbox mechanisms again and clear pinned prompt states."""
    with _STATE_LOCK:
        _BWRAP_USABLE.clear()
        _SEATBELT_USABLE.clear()
        _PINNED_CONTAINMENT.clear()


@contextmanager
def pinned_shell_containment(state: str | None) -> Iterator[None]:
    """Bind a conversation's pinned containment state around prompt rendering."""
    with scoped(_pinned_shell_containment, state):
        yield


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

    True unless this machine is known to have no working mechanism: a present
    ``bwrap`` that no launch has tried yet counts as available.
    :func:`shell_containment_state` is the finer answer, and the one the prompt
    reads.
    """
    return shell_containment_state(policy) != "uncontained"


def shell_containment_state(policy: SandboxPolicy) -> str:
    """How much the shell wrap is known to contain, without executing anything.

    ``"contained"`` once a probe or launch proved the mechanism works here,
    ``"uncontained"`` when there is no mechanism or a probe said it cannot
    start one, and ``"unverified"`` when a mechanism is present and no probe
    or launch has tried it yet.

    Reads only the pinned per-conversation state (if bound around prompt
    rendering) or what earlier probes/launches left in :data:`_BWRAP_USABLE` /
    :data:`_SEATBELT_USABLE`. Never executes a binary itself.
    """
    if not policy.enabled:
        return "uncontained"
    pinned = _pinned_shell_containment.get()
    if pinned is not None:
        return pinned
    return _unpinned_shell_containment_state(policy)


def _unpinned_shell_containment_state(policy: SandboxPolicy) -> str:
    if not policy.enabled:
        return "uncontained"
    system = platform.system()
    if system == "Darwin":
        return _containment_from_cache(shutil.which("sandbox-exec"), _SEATBELT_USABLE)
    if system == "Linux":
        return _containment_from_cache(shutil.which("bwrap"), _BWRAP_USABLE)
    return "uncontained"


def _is_trusted_system_binary(binary: str) -> bool:
    """Whether *binary* is a root-owned, unwritable-by-others file in a system dir.

    Prevents Turn-1 prompt setup from ever executing a repo-local, home-dir, or
    temp-dir binary injected onto ``$PATH``: only a file whose real parent is one
    of :data:`_TRUSTED_SANDBOX_DIRS` qualifies. The process cwd and ``$HOME`` are
    deliberately not consulted — a container that starts in ``/`` or sets
    ``HOME=/`` would otherwise make every system binary untrusted.

    The directory alone is not enough. A package manager's prefix such as
    ``/opt/homebrew/bin`` is a trusted directory the *user* owns, so a binary
    planted there would run before any tool call is approved. The file must also
    belong to root and be unwritable by group and others, which a planted file in
    a user-owned prefix never is.

    The file alone is not enough either. The probe runs the path after this check,
    so whoever can write a directory on the way to it can swap the file (or the
    symlink `$PATH` found) in between. Every directory from the root down to both
    the `$PATH` entry and the real file must also belong to root and be unwritable
    by group and others; then only root can change what runs.
    """
    real = os.path.realpath(binary)
    try:
        info = os.stat(real)
    except OSError:
        return False
    if not stat.S_ISREG(info.st_mode):
        return False
    if os.name == "posix" and not _is_root_locked(info):
        return False
    parent = os.path.dirname(real)
    trusted_dirs = {
        os.path.realpath(d) for d in _TRUSTED_SANDBOX_DIRS if os.path.isdir(d)
    }
    if parent not in trusted_dirs:
        return False
    if os.name != "posix":
        return True
    found_in = os.path.dirname(os.path.abspath(binary))
    return _are_ancestors_root_locked(found_in) and _are_ancestors_root_locked(parent)


def _is_root_locked(info: os.stat_result) -> bool:
    """Whether root owns it and neither group nor others can write it."""
    return info.st_uid == 0 and not info.st_mode & 0o022


def _are_ancestors_root_locked(directory: str) -> bool:
    """Whether *directory* and every directory above it are root-locked."""
    current = directory
    while True:
        try:
            if not _is_root_locked(os.stat(current)):
                return False
        except OSError:
            return False
        above = os.path.dirname(current)
        if above == current:
            return True
        current = above


def probe_shell_sandbox(policy: SandboxPolicy) -> str:
    """Probe a trusted system OS sandbox binary once per process and return its state.

    Safe to run asynchronously before Turn-1 prompt rendering so the system
    prompt already reflects the verified ``"contained"`` / ``"uncontained"``
    status on Turn 1 without breaking prompt prefix caching on Turn 2. Untrusted
    custom ``$PATH`` binaries are never executed here and stay ``"unverified"``
    until an approved tool launch runs them.
    """
    if not policy.enabled:
        return "uncontained"
    system = platform.system()
    if system == "Darwin":
        binary = shutil.which("sandbox-exec")
        if binary is not None and _is_trusted_system_binary(binary):
            is_seatbelt_usable(binary)
    elif system == "Linux":
        binary = shutil.which("bwrap")
        if binary is not None and _is_trusted_system_binary(binary):
            is_bwrap_usable(binary)
    return _unpinned_shell_containment_state(policy)


def resolve_session_containment_state(session_key: str, policy: SandboxPolicy) -> str:
    """Resolve and pin a conversation's containment state for Turn 1 and beyond.

    Probes trusted system binaries on Turn 1 so Turn 1 gets the final verdict,
    and pins that verdict for the rest of the conversation (even if a non-trusted
    custom PATH binary later runs) so the system prompt prefix stays byte-stable.
    An explicit toggle changing ``policy.enabled`` (e.g. ``/sandbox``) updates
    the pinned state immediately.
    """
    if not policy.enabled:
        if session_key:
            with _STATE_LOCK:
                _PINNED_CONTAINMENT[session_key] = (False, "uncontained")
                _PINNED_CONTAINMENT.move_to_end(session_key)
                while len(_PINNED_CONTAINMENT) > _MAX_WARNED_SESSIONS:
                    _PINNED_CONTAINMENT.popitem(last=False)
        return "uncontained"
    if session_key:
        with _STATE_LOCK:
            cached = _PINNED_CONTAINMENT.get(session_key)
            if cached is not None and cached[0] == policy.enabled:
                _PINNED_CONTAINMENT.move_to_end(session_key)
                return cached[1]
    state = probe_shell_sandbox(policy)
    if session_key:
        with _STATE_LOCK:
            _PINNED_CONTAINMENT[session_key] = (policy.enabled, state)
            _PINNED_CONTAINMENT.move_to_end(session_key)
            while len(_PINNED_CONTAINMENT) > _MAX_WARNED_SESSIONS:
                _PINNED_CONTAINMENT.popitem(last=False)
    return state


def shell_containment_change_line(
    session_key: str, policy: SandboxPolicy
) -> str | None:
    """The containment correction this turn's live context should carry, or None.

    The system prompt states the conversation's pinned Turn-1 verdict and stays
    byte-identical to keep the prefix cache. A probe, a launch, or the mechanism
    leaving the machine can still change what is true, so the change is reported
    here — once — instead of rewriting the prompt and dropping the cache.
    """
    if not session_key:
        return None
    with _STATE_LOCK:
        pinned = _PINNED_CONTAINMENT.get(session_key)
    if pinned is None:
        return None
    current = _unpinned_shell_containment_state(policy)
    with _STATE_LOCK:
        if current == pinned[1]:
            _REPORTED_CONTAINMENT.pop(session_key, None)
            return None
        if _REPORTED_CONTAINMENT.get(session_key) == current:
            return None
        _REPORTED_CONTAINMENT[session_key] = current
        _REPORTED_CONTAINMENT.move_to_end(session_key)
        while len(_REPORTED_CONTAINMENT) > _MAX_WARNED_SESSIONS:
            _REPORTED_CONTAINMENT.popitem(last=False)
    return _render_containment_change(current, policy)


def forget_shell_containment_changes() -> None:
    """Let the next turn report a conversation's containment change again.

    For a process that runs more than one scenario — the test suite does — where
    a change reported in one test must not silence the next.
    """
    with _STATE_LOCK:
        _REPORTED_CONTAINMENT.clear()


def _render_containment_change(current: str, policy: SandboxPolicy) -> str:
    # No line may claim what brought the state here: the change can come from a
    # probe, an approved launch, or the mechanism appearing or leaving the
    # machine. Only the state itself is known.
    if current == "contained":
        return (
            "- Sandbox: the wrap now works here — shell commands run contained. The "
            "system prompt still describes the Turn-1 state, which was unproven when "
            "this conversation started."
        )
    if current == "uncontained":
        # What an uncontained shell call actually does is the fallback's call, and
        # saying it runs directly under `deny` would be a lie the model then reasons
        # from.
        if policy.fallback == "deny":
            return (
                "- Sandbox: OS-level containment is no longer available on this "
                "machine and the fallback is 'deny' — shell commands are refused, not "
                "run directly. The system prompt still describes the Turn-1 state."
            )
        return (
            "- Sandbox: the wrap is no longer available on this machine — shell "
            "commands now run directly, outside the file boundary. The system prompt "
            "still describes the Turn-1 state."
        )
    return (
        "- Sandbox: the wrap is present and still unproven — nothing has shown it "
        "works here, so treat a shell command as reaching the machine directly."
    )


def _containment_from_cache(binary: str | None, cache: dict[str, bool]) -> str:
    """Map an installed binary path and its cached usability verdict to a state."""
    if binary is None:
        return "uncontained"
    with _STATE_LOCK:
        verdict = cache.get(binary)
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
    with _STATE_LOCK:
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
    usable = _can_probe_succeed(probe)
    with _STATE_LOCK:
        _BWRAP_USABLE[bwrap] = usable
    return usable


def _can_seatbelt_start(sandbox_exec: str) -> bool:
    """Whether *sandbox_exec* can apply a Seatbelt profile here, probed once per path.

    Inside a nested macOS sandbox (such as an IDE or CI Seatbelt container),
    `sandbox-exec` is on PATH but every launch fails with exit 71
    (`sandbox_apply: Operation not permitted`). Probing once lets the wrapper
    take the configured fallback instead of crashing every command.
    """
    with _STATE_LOCK:
        cached = _SEATBELT_USABLE.get(sandbox_exec)
    if cached is not None:
        return cached
    probe = [sandbox_exec, "-p", "(version 1)(allow default)", "/usr/bin/true"]
    usable = _can_probe_succeed(probe)
    with _STATE_LOCK:
        _SEATBELT_USABLE[sandbox_exec] = usable
    return usable


def _can_probe_succeed(probe: list[str]) -> bool:
    """Execute a minimal probe command and return whether it succeeded."""
    try:
        done = subprocess.run(probe, capture_output=True, timeout=10)
        return done.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def is_bwrap_usable(bwrap: str | None = None) -> bool:
    """Whether this machine's bwrap — or *bwrap*, if given — can start a sandbox.

    *bwrap* lets a caller that already resolved the path ask about that path
    rather than resolving it again.
    """
    path = bwrap if bwrap is not None else shutil.which("bwrap")
    return path is not None and _can_bwrap_start(path)


def is_seatbelt_usable(sandbox_exec: str | None = None) -> bool:
    """Whether this machine's sandbox-exec — or *sandbox_exec*, if given — can apply a profile.

    *sandbox_exec* lets a caller that already resolved the path ask about that
    path rather than resolving it again.
    """
    path = sandbox_exec if sandbox_exec is not None else shutil.which("sandbox-exec")
    return path is not None and _can_seatbelt_start(path)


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
    if not is_seatbelt_usable(sandbox_exec):
        return _fallback(
            plain, policy, "sandbox-exec cannot apply a sandbox profile here"
        )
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


def _warning_session_key() -> str:
    """Identify the current conversation or sub-agent for warning deduplication."""
    chat_id = get_current_chat_session_id()
    run_id = get_current_agent_run_scope()
    if chat_id and run_id:
        return f"{chat_id}:{run_id}"
    return chat_id or run_id or ""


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
    session = _warning_session_key()
    with _STATE_LOCK:
        reasons = _WARNED_SESSIONS.get(session)
        if reasons is None:
            reasons = set()
            _WARNED_SESSIONS[session] = reasons
            while len(_WARNED_SESSIONS) > _MAX_WARNED_SESSIONS:
                _WARNED_SESSIONS.popitem(last=False)
        else:
            _WARNED_SESSIONS.move_to_end(session)
        if reason in reasons:
            return plain, None
        reasons.add(reason)
    return plain, (
        f"[WARNING] sandbox unavailable ({reason}); "
        "the command ran WITHOUT OS-level isolation "
        "(reported once per session)"
    )
