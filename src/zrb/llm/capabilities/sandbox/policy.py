"""Sandbox policy: what LLM-initiated tool calls may touch on the filesystem.

Consumed by both the in-process FS gate (``zrb.llm.engine.agent.gates``) and the
OS shell wrapper (``os_sandbox``). The deployment default
(``CFG.LLM_SANDBOX_ENABLED``) is ``True``; a bare ``SandboxPolicy()`` defaults
to ``enabled=False`` so an explicitly disabled policy is a no-op for every
consumer.
"""

from __future__ import annotations

import os
import platform
import tempfile
from dataclasses import dataclass, replace

from zrb.attr.type import BoolAttr
from zrb.config.config import CFG
from zrb.config.mixins.llm.sandbox import DEFAULT_LLM_SANDBOX_DENY_READ_PATHS
from zrb.context.any_context import AnyContext
from zrb.util.attr import get_bool_attr

DEFAULT_DENY_READ_PATHS: tuple[str, ...] = DEFAULT_LLM_SANDBOX_DENY_READ_PATHS

# Where a build or package install writes: the caches that keep `npm install`,
# `cargo build`, `go build`, `pip`, `uv` and the like from re-downloading the
# world. Caches only — nothing on `PATH` and no application state — and they
# join the automatic writable set only (an explicit list is the user's
# boundary). Missing directories are created only right before launching a
# sandboxed subprocess (`ensure_dirs=True`), never during read-only queries.
DEFAULT_CACHE_ROOTS: tuple[str, ...] = (
    "~/.cache",
    "~/.npm",
    "~/.cargo/registry",
    "~/.cargo/git",
    "~/.gradle/caches",
    "~/.m2/repository",
    "~/go/pkg/mod",
)

# macOS-specific user cache directory used by pip, uv, go, Homebrew and other
# toolchains. Kept separate so Linux hosts never create `~/Library/Caches`.
DEFAULT_DARWIN_CACHE_ROOTS: tuple[str, ...] = ("~/Library/Caches",)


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


def _default_cache_roots() -> tuple[str, ...]:
    """The automatic cache roots for the current platform."""
    if platform.system() == "Darwin":
        return (*DEFAULT_CACHE_ROOTS, *DEFAULT_DARWIN_CACHE_ROOTS)
    return DEFAULT_CACHE_ROOTS


def _usable_cache_root(path: str, *, ensure_dir: bool = False) -> str | None:
    """The resolved cache root to grant, optionally creating it before binding.

    A package manager that has never run has no `~/.npm`, and a root that is
    absent cannot be bound: the first `npm install` inside the sandbox would be
    refused the one directory it exists to write. When *ensure_dir* is True
    (right before launching a sandboxed OS subprocess), missing directories are
    created; read-only callers leave the filesystem untouched. A path that
    resolves outside home and temp, sits at an existing non-directory, or
    cannot be created is skipped.
    """
    root = resolve_real(path)
    if not _is_trusted_cache_root(root):
        return None
    if ensure_dir:
        try:
            os.makedirs(root, exist_ok=True)
        except OSError:
            return None
        return root if os.path.isdir(root) else None
    if os.path.exists(root) and not os.path.isdir(root):
        return None
    return root


def _append_temp_roots(roots: list[str]) -> tuple[str, ...]:
    roots.append(resolve_real(tempfile.gettempdir()))
    if os.name == "posix":
        roots.append(resolve_real("/tmp"))
    return tuple(dict.fromkeys(roots))


def resolved_workspace_roots(policy: SandboxPolicy) -> tuple[str, ...]:
    """Realpath'd workspace roots: cwd, worktree, and temp (no caches, no writes).

    Used by read-only hooks (memory reviewer, finish nudge) that need to check
    files the turn touched without granting read access to package caches or
    creating directories in ``$HOME`` at startup.
    """
    if policy.writable_paths:
        roots = [resolve_real(p) for p in policy.writable_paths]
    else:
        roots = [
            resolve_real(os.getcwd()),
            resolve_real(CFG.LLM_WORKTREE_DIR),
        ]
    return _append_temp_roots(roots)


def resolved_writable_roots(
    policy: SandboxPolicy, *, ensure_dirs: bool = False
) -> tuple[str, ...]:
    """Realpath'd roots a tool call may write under.

    The automatic root is the process cwd, never a per-call ``cwd`` (that
    would let the model pick its own boundary, e.g. ``cwd="/"``). The temp
    dir is always included because the shell tool's PID-tracking wrapper
    writes a temp file from inside the sandbox; realpath covers Darwin's
    ``/tmp`` → ``/private/tmp`` symlink.

    The configured worktree root and notes directory join the automatic set:
    linked worktrees live outside the checkout, and notes outside the memory
    store are auto-approved for file tools. Neither is added to an explicit
    list: that list is the user's boundary.

    The package caches (``DEFAULT_CACHE_ROOTS``, plus ``~/Library/Caches`` on
    macOS) join it for the same reason: a contained shell that cannot write
    ``~/.npm`` or ``~/go/pkg/mod`` turns builds into failures. Only caches:
    nothing on ``PATH`` and no application state is automatic. Missing cache
    directories are created only when *ensure_dirs* is True and ``policy.enabled``
    is True (right before launching a sandboxed subprocess); read-only queries
    never write to ``$HOME``.
    """
    if policy.writable_paths:
        roots = [resolve_real(p) for p in policy.writable_paths]
    else:
        should_create = ensure_dirs and policy.enabled
        roots = [
            resolve_real(os.getcwd()),
            resolve_real(CFG.LLM_WORKTREE_DIR),
            resolve_real(CFG.LLM_NOTES_DIR),
            *(
                root
                for root in (
                    _usable_cache_root(p, ensure_dir=should_create)
                    for p in _default_cache_roots()
                )
                if root is not None
            ),
        ]
    return _append_temp_roots(roots)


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
