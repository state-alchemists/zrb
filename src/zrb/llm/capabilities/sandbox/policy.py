"""Sandbox policy: what LLM-initiated tool calls may touch on the filesystem.

Consumed by both the in-process FS gate (``zrb.llm.engine.agent.gates``) and the
OS shell wrapper (``os_sandbox``). With ``enabled=False`` (the default) every
consumer is a no-op.
"""

from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass, replace

from zrb.attr.type import BoolAttr
from zrb.config.config import CFG
from zrb.config.mixins.llm.sandbox import DEFAULT_LLM_SANDBOX_DENY_READ_PATHS
from zrb.context.any_context import AnyContext
from zrb.util.attr import get_bool_attr

DEFAULT_DENY_READ_PATHS: tuple[str, ...] = DEFAULT_LLM_SANDBOX_DENY_READ_PATHS

# Where a build, a package install or a toolchain update writes: the caches
# that keep `npm install`, `cargo build`, `go build`, `pip --user` and the like
# from re-downloading the world, and the roots those installers put binaries in.
# They join the automatic writable set only — an explicit list is the user's
# boundary — and one this machine does not have is skipped, because the
# sandbox cannot create a directory it may not write to.
DEFAULT_CACHE_ROOTS: tuple[str, ...] = (
    "~/.cache",
    "~/.npm",
    "~/.cargo/registry",
    "~/.cargo/git",
    "~/.gradle/caches",
    "~/.m2/repository",
)


@dataclass(frozen=True)
class SandboxPolicy:
    """Filesystem containment rules for LLM tool calls.

    ``writable_paths`` empty means automatic: the process working directory
    plus the system temp directory, resolved at check time (see
    ``resolved_writable_roots``).

    ``read_paths`` is the read allow-list, and empty means none: a read may
    reach anywhere except a deny-read root. A non-empty list narrows that to
    the listed roots, for a caller whose whole reason to read is one directory —
    a hook verifying a claim against the file the turn touched, say. It is set by
    code, never by config: the deployment's deny list is a floor, and a caller
    that reads nothing but its own workspace says so where it builds its agent.
    """

    enabled: bool = False
    writable_paths: tuple[str, ...] = ()
    deny_read_paths: tuple[str, ...] = DEFAULT_DENY_READ_PATHS
    fallback: str = "warn"  # "warn" | "deny" when no OS mechanism exists
    allow_escape: bool = True  # honor dangerously_skip_sandbox
    read_paths: tuple[str, ...] = ()


# What the ``sandbox=`` task argument accepts; see ``coerce_sandbox``.
SandboxInput = SandboxPolicy | bool | None


def resolve_sandbox_policy_from_config() -> SandboxPolicy:
    """Build the policy from ``CFG.LLM_SANDBOX_*``."""
    return SandboxPolicy(
        enabled=CFG.LLM_SANDBOX_ENABLED,
        writable_paths=tuple(CFG.LLM_SANDBOX_WRITABLE_PATHS),
        deny_read_paths=tuple(CFG.LLM_SANDBOX_DENY_READ_PATHS),
        fallback=CFG.LLM_SANDBOX_FALLBACK,
        allow_escape=CFG.LLM_SANDBOX_ALLOW_ESCAPE_ENABLED,
    )


def coerce_sandbox(
    ctx: AnyContext, raw: SandboxInput | BoolAttr
) -> SandboxPolicy | None:
    """Coerce a user-facing ``sandbox`` value into a policy.

    ``None`` → ``None`` (use ambient/CFG resolution), ``SandboxPolicy`` →
    itself, ``True``/``False`` → the config-derived policy with ``enabled``
    forced. Mirrors ``zrb.llm.capabilities.permission.resolve_policy``.
    """
    if raw is None:
        return None
    if isinstance(raw, SandboxPolicy):
        return raw
    sandbox = get_bool_attr(ctx, raw)
    return replace(resolve_sandbox_policy_from_config(), enabled=sandbox)


def resolve_real(path: str) -> str:
    """Canonicalize a tool-supplied path: ``~`` → abs → realpath.

    ``realpath`` resolves the existing prefix and keeps the non-existent tail,
    which is what write checks need for not-yet-created targets
    (``write_file`` creates parent directories).
    """
    return os.path.realpath(os.path.abspath(os.path.expanduser(path)))


def _is_inside(root: str, parent: str) -> bool:
    """Whether *root* is strictly under *parent*, both already realpath'd."""
    if root == parent:
        return False
    try:
        return os.path.commonpath((root, parent)) == parent
    except ValueError:  # different drives on Windows, no common prefix
        return False


def _is_trusted_cache_root(root: str) -> bool:
    """Whether an automatic cache root is narrow enough to grant unasked.

    ``realpath`` follows symlinks, so ``~/.cache -> /`` would otherwise make the
    whole filesystem writable once bwrap has bound it. An automatic root stays
    strictly inside the home directory or the temp dir and never sits at a mount
    root: a cache that resolves anywhere else is one the user names in the
    writable-paths setting.
    """
    if os.path.dirname(root) == root:
        return False
    return _is_inside(root, resolve_real("~")) or _is_inside(
        root, resolve_real(tempfile.gettempdir())
    )


def _usable_cache_root(path: str) -> str | None:
    """The resolved cache root to grant, creating it when the tool has not yet.

    A package manager that has never run has no `~/.npm`, and a root that is
    absent cannot be bound: the first `npm install` inside the sandbox would be
    refused the one directory it exists to write. Creating a standard
    toolchain's cache directory is the only write this function does, and it is
    the write the tool would have made itself. A path that resolves outside home
    and temp, or cannot be created, is skipped.
    """
    root = resolve_real(path)
    if not _is_trusted_cache_root(root):
        return None
    try:
        os.makedirs(root, exist_ok=True)
    except OSError:
        return None
    return root if os.path.isdir(root) else None


def resolved_writable_roots(policy: SandboxPolicy) -> tuple[str, ...]:
    """Realpath'd roots a tool call may write under.

    The automatic root is the process cwd, never a per-call ``cwd`` (that
    would let the model pick its own boundary, e.g. ``cwd="/"``). The temp
    dir is always included because the shell tool's PID-tracking wrapper
    writes a temp file from inside the sandbox; realpath covers Darwin's
    ``/tmp`` → ``/private/tmp`` symlink.

    The configured worktree root joins the automatic set: linked worktrees
    live outside the checkout, so without it a sandboxed session could not
    create — or later write inside — the worktree it just asked for. It is
    not added to an explicit list: that list is the user's boundary, and a
    worktree outside it is refused with a message naming the setting.

    The package caches (``DEFAULT_CACHE_ROOTS``) join it for the same reason: a
    contained shell that cannot write ``~/.npm`` turns ``npm install`` into a
    failure, and the sandbox is meant to bound reach, not to break the
    toolchain. Only caches: a directory the shell can write is a directory it
    can plant a file in, so nothing on ``PATH`` and no application state is
    automatic. A root this machine has not created yet is created, so a first
    `npm install` has somewhere to write, and one that resolves outside home and
    temp — ``~/.cache -> /`` must not hand the filesystem over — is skipped.
    """
    if policy.writable_paths:
        roots = [resolve_real(p) for p in policy.writable_paths]
    else:
        roots = [
            resolve_real(os.getcwd()),
            resolve_real(CFG.LLM_WORKTREE_DIR),
            *(
                root
                for root in (_usable_cache_root(p) for p in DEFAULT_CACHE_ROOTS)
                if root is not None
            ),
        ]
    roots.append(resolve_real(tempfile.gettempdir()))
    if os.name == "posix":
        roots.append(resolve_real("/tmp"))
    return tuple(dict.fromkeys(roots))


def resolved_deny_read_roots(policy: SandboxPolicy) -> tuple[str, ...]:
    """Realpath'd deny-read roots, skipping entries absent on this machine."""
    roots = []
    for p in policy.deny_read_paths:
        rp = resolve_real(p)
        if os.path.exists(rp):
            roots.append(rp)
    return tuple(dict.fromkeys(roots))


def resolved_read_roots(policy: SandboxPolicy) -> tuple[str, ...]:
    """Realpath'd roots a read is confined to, or ``()`` for no confinement.

    Unlike the deny list, an entry that is not on disk is kept: confinement is
    what the caller asked for, and dropping an absent root would widen it.
    """
    return tuple(dict.fromkeys(resolve_real(p) for p in policy.read_paths))
