"""Git section of ``<live-context>``: collecting it, and diffing it against the last turn."""

from __future__ import annotations

import os
import subprocess
from collections.abc import Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from typing import NamedTuple

from zrb.config.config import CFG
from zrb.llm.contracts.util.live_context_block import split_live_context

_UNCHANGED_LINE = "- Git: unchanged since the last turn."


class GitFutures(NamedTuple):
    branch: "Future[subprocess.CompletedProcess[str]]"
    status: "Future[subprocess.CompletedProcess[str]]"
    log: "Future[subprocess.CompletedProcess[str]]"
    worktrees: "Future[list[str]]"


def submit_git_queries(
    pool: ThreadPoolExecutor, timeout: float, cwd: str | None = None
) -> GitFutures:
    """Start the git queries on *pool*; *timeout* is in seconds."""
    return GitFutures(
        branch=pool.submit(_run_git, ["branch", "--show-current"], timeout, cwd),
        status=pool.submit(_run_git, ["status", "--short"], timeout, cwd),
        log=pool.submit(_run_git, ["log", "--oneline", "-5"], timeout, cwd),
        worktrees=pool.submit(_collect_worktree_lines, timeout, cwd),
    )


def render_git_lines(futures: GitFutures) -> list[str]:
    """Wait for the queries and render them; a failed query leaves its line out."""
    lines: list[str] = []
    try:
        branch = futures.branch.result().stdout.strip() or "(detached)"
        status = futures.status.result().stdout.strip()
        status_str = (
            "Clean" if not status else f"Dirty ({len(status.splitlines())} changes)"
        )
        lines.append(f"- Git: {branch} ({status_str})")
    except Exception as e:
        CFG.LOGGER.debug(f"Failed to read git status for live context: {e}")
    try:
        recent_log = futures.log.result().stdout.strip()
        if recent_log:
            log_lines = "\n".join(f"  {line}" for line in recent_log.splitlines())
            lines.append(f"- Recent commits:\n{log_lines}")
    except Exception as e:
        CFG.LOGGER.debug(f"Failed to read git log for live context: {e}")
    lines.extend(futures.worktrees.result())
    return lines


def read_git_baseline(message_history: "Sequence[object]") -> str | None:
    """One block holding the newest known status/worktrees and every known commit.

    ``None`` when no block in *message_history* yields both a status and a
    commit list: a partial baseline would label old commits as new.
    """
    status, commits, worktrees = _merge_baseline_sections(
        _read_recent_live_contexts(message_history)
    )
    if not (status and commits):
        return None
    return _render_git_baseline(status, commits, worktrees)


def render_git_delta(current: list[str], previous_block: str | None) -> list[str]:
    """What changed in git since *previous_block*, or the full state without one.

    Time always renders in full; only the git section shrinks to a delta.
    """
    if not current or previous_block is None:
        return current
    before = _parse_git_state(_read_previous_git_lines(previous_block))
    now = _parse_git_state(_flatten_lines(current))
    if now == before:
        return [_UNCHANGED_LINE]
    lines: list[str] = []
    if now["status"] != before["status"]:
        lines.extend(now["status"])
    known = {_get_commit_key(commit) for commit in before["commits"]}
    new_commits = [
        commit for commit in now["commits"] if _get_commit_key(commit) not in known
    ]
    if new_commits:
        lines.append("- Recent commits (new since the last turn):")
        lines.extend(f"  {commit}" for commit in new_commits)
    if now["worktrees"] != before["worktrees"]:
        lines.append("- Worktrees:")
        lines.extend(f"  {worktree}" for worktree in now["worktrees"])
    return lines or [_UNCHANGED_LINE]


def _run_git(
    args: list[str], timeout: float, cwd: str | None = None
) -> "subprocess.CompletedProcess[str]":
    return subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, timeout=timeout
    )


def _collect_worktree_lines(timeout: float, cwd: str | None = None) -> list[str]:
    """Render linked worktrees from the current repository, best effort."""
    try:
        result = _run_git(["worktree", "list", "--porcelain"], timeout, cwd)
    except (OSError, subprocess.SubprocessError):
        return []
    if result.returncode != 0:
        return []
    entries = _parse_worktree_porcelain(result.stdout)
    if not entries:
        return []
    current = os.path.realpath(cwd or os.getcwd())
    lines = ["- Worktrees:"]
    for path, branch in entries:
        marker = ", current" if os.path.realpath(path) == current else ""
        lines.append(f"  - {branch} @ {path}{marker}")
    return lines


def _parse_worktree_porcelain(stdout: str) -> list[tuple[str, str]]:
    entries: list[tuple[str, str]] = []
    path = branch = ""
    prunable = False
    for line in (*stdout.splitlines(), ""):
        if line.startswith("worktree "):
            path = line.removeprefix("worktree ")
        elif line.startswith("branch "):
            branch = line.removeprefix("branch refs/heads/")
        elif line.startswith("prunable "):
            prunable = True
        elif not line and path:
            if not prunable:
                entries.append((path, branch or "(detached)"))
            path, branch, prunable = "", "", False
    return entries


def _read_recent_live_contexts(message_history: "Sequence[object]") -> list[str]:
    """Unwrapped live-context blocks, newest first."""
    blocks: list[str] = []
    for message in reversed(message_history):
        parts = getattr(message, "parts", None) or []
        for part in reversed(parts):
            block = _find_live_context(getattr(part, "content", None))
            if block:
                blocks.append(_unwrap_live_context(block))
    return blocks


def _find_live_context(content: object) -> str | None:
    """The block in a string prompt, or in the trailing item of a multimodal one."""
    if isinstance(content, str):
        return split_live_context(content)[1]
    if isinstance(content, list):
        for item in reversed(content):
            if isinstance(item, str):
                block = split_live_context(item)[1]
                if block:
                    return block
    return None


def _unwrap_live_context(block: str) -> str:
    """The block's content, without the wrapper tags the prompt carries."""
    text = block.strip()
    if text.startswith("<live-context>"):
        text = text[len("<live-context>") :]
    if text.endswith("</live-context>"):
        text = text[: -len("</live-context>")]
    return text.strip()


def _merge_baseline_sections(
    blocks: list[str],
) -> tuple[list[str], list[str], list[str]]:
    """(status, commits, worktrees) merged from the newest block to the oldest."""
    status: list[str] = []
    commits: list[str] = []
    worktrees: list[str] = []
    seen: set[str] = set()
    for block in blocks:
        parsed = _parse_git_state(_flatten_lines(_read_previous_git_lines(block)))
        status = status or parsed["status"]
        worktrees = worktrees or parsed["worktrees"]
        _extend_new_commits(commits, seen, parsed["commits"])
        if status and worktrees and commits:
            break
    return status, commits, worktrees


def _extend_new_commits(commits: list[str], seen: set[str], found: list[str]) -> None:
    """Append commits not already in *seen*, preserving render order."""
    for commit in found:
        key = _get_commit_key(commit)
        if key in seen:
            continue
        seen.add(key)
        commits.append(commit)


def _render_git_baseline(
    status: list[str], commits: list[str], worktrees: list[str]
) -> str:
    """A block `render_git_delta` can parse: status, then commits, then worktrees."""
    lines = list(status)
    if commits:
        lines.append("- Recent commits:")
        lines.extend(f"  {commit}" for commit in commits)
    if worktrees:
        lines.append("- Worktrees:")
        lines.extend(f"  {worktree}" for worktree in worktrees)
    return "\n".join(lines)


def _read_previous_git_lines(block: str) -> list[str]:
    """The git lines of a previous live-context block, in render order."""
    lines: list[str] = []
    active = False
    for line in block.splitlines():
        if line.startswith(("- Git:", "- Recent commits", "- Worktrees:")):
            active = True
        elif not line.startswith("  "):
            active = False
        if active:
            lines.append(line)
    return lines


def _flatten_lines(lines: list[str]) -> list[str]:
    """One entry per rendered line: git log and worktrees arrive as blocks."""
    flattened: list[str] = []
    for line in lines:
        flattened.extend(line.splitlines())
    return flattened


def _parse_git_state(lines: list[str]) -> dict[str, list[str]]:
    """Split rendered git lines into status, commits and worktrees."""
    state: dict[str, list[str]] = {"status": [], "commits": [], "worktrees": []}
    section: str | None = None
    for line in lines:
        if line.startswith("- Git:"):
            state["status"] = [line]
            section = None
        elif line.startswith("- Recent commits"):
            section = "commits"
        elif line.startswith("- Worktrees:"):
            section = "worktrees"
        elif section and line.startswith("  "):
            state[section].append(line.strip())
        else:
            section = None
    return state


def _get_commit_key(line: str) -> str:
    """The hash prefix that identifies a rendered commit line."""
    parts = line.split()
    return parts[0] if parts else ""
