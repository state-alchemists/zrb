"""Read-only git probes for isolated delegation worktree cleanup."""

from __future__ import annotations

import asyncio


async def has_worktree_changes(worktree_path: str) -> bool:
    """Whether *worktree_path* has any uncommitted change (`git status --short`)."""
    _, out = await _run_git_probe(worktree_path, "status", "--short")
    return bool(out)


async def get_current_head_sha(cwd: str) -> str:
    """Return ``git rev-parse HEAD`` in *cwd*, or ``""`` if it fails."""
    code, out = await _run_git_probe(cwd, "rev-parse", "HEAD")
    return out if code == 0 else ""


async def has_worktree_new_commits(worktree_path: str, base_sha: str) -> bool:
    """Whether *worktree_path*'s branch has any commit beyond *base_sha*.

    Unknown answers return True so cleanup never force-deletes unverified commits.
    """
    if not base_sha:
        return True
    code, count = await _run_git_probe(
        worktree_path, "rev-list", "--count", f"{base_sha}..HEAD"
    )
    if code != 0:
        return True
    return count.isdigit() and int(count) > 0


async def _run_git_probe(cwd: str, *args: str) -> tuple[int, str]:
    """Run ``git *args`` in *cwd* with fsmonitor and hooks disabled."""
    # A worktree's `.git/config` can name a monitor or hook program; both stay
    # off for read-only probes, and `-c` must precede the subcommand.
    proc = await asyncio.create_subprocess_exec(
        "git",
        "-c",
        "core.fsmonitor=false",
        "-c",
        "core.hooksPath=/dev/null",
        *args,
        cwd=cwd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, _ = await proc.communicate()
    return proc.returncode or 0, stdout.decode().strip()
