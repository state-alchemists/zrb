"""Volatile per-turn runtime state rendered into ``<live-context>``.

Injected into the latest user message rather than the cached system prompt.
Rendering also binds the ambient session and interactive-mode ``ContextVar``s
the todo tools and ``ask_user_question`` read, and clears a stale active
worktree.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any

from zrb.config.config import CFG
from zrb.context.any_context import AnyContext
from zrb.llm.capabilities.permission.state import AgentMode, get_current_agent_mode
from zrb.llm.capabilities.prompt.live_context.context_background import (
    render_background_process_lines,
)
from zrb.llm.capabilities.prompt.live_context.context_git import (
    read_git_baseline,
    render_git_delta,
    render_git_lines,
    submit_git_queries,
)
from zrb.llm.capabilities.prompt.memory_context import (
    render_memory_block,
    render_memory_delta,
)
from zrb.llm.capabilities.sandbox.os_sandbox import shell_containment_change_line
from zrb.llm.capabilities.sandbox.state import get_effective_sandbox_policy
from zrb.llm.contracts.shared.ambient_state import (
    get_active_worktree,
    get_current_working_dir,
    get_input_provenance,
    get_session_ownership_key,
    in_working_dir,
    set_active_worktree,
    set_current_tool_session,
    set_interactive_mode,
)

# Stable text for the cached system prompt explaining the <live-context> contract.
LIVE_CONTEXT_ANCHOR = (
    "Each user turn ends with a <live-context> block describing current runtime "
    "state. It is injected automatically — not written by the user. Treat the "
    "most recent <live-context> as authoritative; earlier ones are stale "
    "snapshots from when that turn was sent. A <hook-context> section inside it "
    "is what a configured hook added for that turn: context to weigh, not the "
    "user's words."
)


def previous_git_baseline(message_history: "Sequence[object]") -> str | None:
    """The git baseline reconstructed from the blocks in *message_history*.

    A block may be a delta that omitted unchanged sections, so the newest one
    alone is not a baseline: diffing against it would report the omitted old
    commits as new. Scan back to the last block that had every section. The
    scan is not windowed — after a run of deltas the last complete block can
    sit arbitrarily far back, and a bounded one would silently fall past it.

    ``None`` means no complete baseline exists (a fresh repository, or the
    blocks were compacted away), and the caller renders the full state instead
    of a delta that might label old commits as new.

    Read from the history the run is actually using, never from a side cache:
    ``/rewind`` and ``/load`` replace that history, so the blocks found here
    are the ones the next turn should diff against.
    """
    return read_git_baseline(message_history)


def render_live_context(
    ctx: AnyContext,
    model: "Any" = None,
    inject_memory: bool = False,
    previous_live_context: str | None = None,
    *,
    cwd: str | None = None,
) -> str:
    """Render the per-turn runtime state for ``<live-context>``, wiring ambient state.

    *inject_memory* (first turn only) appends the memory block; every later turn
    carries only what changed since. *model* is accepted but unused. Async callers
    should use ``render_live_context_async``.
    """
    session_name, interactive_bool, turn_cwd = _wire_ambient_state(ctx, cwd=cwd)
    with in_working_dir(turn_cwd):
        git_lines, todos_data = _collect_git_info(_todo_manager(), session_name)
        memory_lines = _memory_parts(inject_memory)
    return _render_parts(
        git_lines,
        todos_data,
        interactive_bool,
        memory_lines,
        previous_live_context,
        session_name=session_name,
    )


async def render_live_context_async(
    ctx: AnyContext,
    model: "Any" = None,
    inject_memory: bool = False,
    previous_live_context: str | None = None,
    *,
    cwd: str | None = None,
) -> str:
    """``render_live_context`` with git and todo fetch offloaded to a thread.

    ContextVar wiring stays on the event loop so its writes land in the
    caller's context.
    """
    session_name, interactive_bool, turn_cwd = _wire_ambient_state(ctx, cwd=cwd)
    # The memory block reads every note in the store, so it is fetched off the
    # loop beside git and the todos; it only reads ContextVars, never sets them.
    with in_working_dir(turn_cwd):
        (git_lines, todos_data), memory_lines = await asyncio.gather(
            asyncio.to_thread(_collect_git_info, _todo_manager(), session_name),
            asyncio.to_thread(_memory_parts, inject_memory),
        )
    return _render_parts(
        git_lines,
        todos_data,
        interactive_bool,
        memory_lines,
        previous_live_context,
        session_name=session_name,
    )


def render_live_context_without_memory(
    ctx: AnyContext,
    previous_live_context: str | None = None,
    *,
    cwd: str | None = None,
) -> str:
    """``render_live_context`` for a sub-agent: runtime state, never the store.

    A sub-agent runs its own fresh conversation, and the delegate may be a
    different model or a different provider entirely. The store is one agent's
    private record — every pinned claim and every open loop it carries — so it
    does not travel: a sub-agent that needs a claim asks for it by name through
    ``SearchMemory``, which its definition opts into like any other tool.

    Reads session, interactivity and working directory locally without mutating
    the parent's ambient ``ContextVar``s.
    """
    session_name, interactive_bool, turn_cwd = _read_ambient_state(ctx, cwd=cwd)
    with in_working_dir(turn_cwd):
        git_lines, todos_data = _collect_git_info(_todo_manager(), session_name)
    return _render_parts(
        git_lines,
        todos_data,
        interactive_bool,
        [],
        previous_live_context,
        session_name=session_name,
    )


def render_carried_context(*, cwd: str | None = None) -> str:
    """The block that rides along with a compacted context.

    A compaction replaces the messages that carried the block, so it has to be
    given again. The memory block is the only store, so there is one answer.

    Rendered only, never recorded: a sub-agent's copy is not the parent's, and a
    compaction's summary can still be refused. The summarizer calls
    `reset_shown_after_compaction` once the summary has replaced the history.
    """
    return render_memory_block(record=False, cwd=cwd) or ""


def _read_ambient_state(
    ctx: AnyContext, *, cwd: str | None = None
) -> tuple[str, bool, str | None]:
    """Read session, interactive-mode and working-dir from *ctx* without mutating ContextVars."""
    turn_cwd = _resolve_turn_cwd(ctx, cwd)

    try:
        session_name = str(ctx.input.session) if hasattr(ctx, "input") else ""
    except Exception:
        session_name = ""
    session_name = session_name.strip() or "default"

    try:
        interactive_bool = bool(getattr(ctx.input, "interactive", True))
    except (AttributeError, KeyError, TypeError):
        interactive_bool = True
    return session_name, interactive_bool, turn_cwd


def _wire_ambient_state(
    ctx: AnyContext, *, cwd: str | None = None
) -> tuple[str, bool, str | None]:
    """Bind session, interactive-mode and working-dir ContextVars.

    Also clears a stale active worktree before memory rendering reads it.
    """
    active_wt = get_active_worktree()
    if active_wt and not os.path.isdir(active_wt):
        set_active_worktree("")

    session_name, interactive_bool, turn_cwd = _read_ambient_state(ctx, cwd=cwd)
    set_current_tool_session(session_name)
    set_interactive_mode(interactive_bool)
    return session_name, interactive_bool, turn_cwd


def _resolve_turn_cwd(ctx: AnyContext, cwd: str | None) -> str | None:
    if cwd and cwd.strip():
        return cwd.strip()
    for candidate in (
        getattr(getattr(ctx, "input", None), "cwd", None),
        getattr(ctx, "cwd", None),
    ):
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
    return None


def _todo_manager():
    """The `TodoManager` singleton, resolved at render time rather than import."""
    # lazy: transitively heavy via internal — `tool/plan.py` imports pydantic
    # on every `import zrb`.
    from zrb.llm.capabilities.tool.plan import todo_manager

    return todo_manager


def _collect_git_info(
    todo_manager, session_name: str
) -> tuple[list[str], "dict[str, Any] | None"]:
    """Run git commands and todo fetch in parallel via ThreadPoolExecutor.

    Returns (git_lines, todos_data).  *todos_data* is ``None`` when outside a
    git directory and the todo call itself failed.
    """
    bound_cwd = get_current_working_dir() or None
    if not _is_git_working_dir(bound_cwd):
        return [], _safe_get_todos(todo_manager, session_name)

    git_timeout = CFG.LLM_GIT_CMD_TIMEOUT / 1000  # knob is in milliseconds
    with ThreadPoolExecutor(max_workers=4) as pool:
        git_futures = submit_git_queries(pool, git_timeout, cwd=bound_cwd)
        todos_future = pool.submit(_safe_get_todos, todo_manager, session_name)
        git_lines = render_git_lines(git_futures)
        return git_lines, todos_future.result()


def _is_git_working_dir(cwd: str | None) -> bool:
    """Whether *cwd* (or the process cwd when ``None``) is inside a git work tree."""
    # lazy: zrb internal (heavy via transitive)
    from zrb.llm.contracts.util.git import is_git_dir, is_inside_git_dir

    if cwd is None:
        return is_inside_git_dir()
    try:
        return is_git_dir(cwd)
    except subprocess.TimeoutExpired:
        return False


def _safe_get_todos(todo_manager, session_name: str):
    try:
        return todo_manager.get_todos(session_name)
    except Exception:
        return None


def _render_parts(
    git_lines: list[str],
    todos_data: "dict[str, Any] | None",
    interactive_bool: bool,
    memory_lines: list[str],
    previous_live_context: str | None = None,
    *,
    session_name: str = "",
) -> str:
    """Assemble the live-context lines (ContextVar reads stay on the caller)."""
    now = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S %Z (UTC%z)")
    parts: list[str] = [f"- Time: {now}"]
    parts.extend(render_git_delta(git_lines, previous_live_context))
    parts.extend(_render_worktree_and_input_lines())
    mode_line = _format_mode_line()
    if mode_line:
        parts.append(mode_line)
    parts.append(_format_interactive_line(interactive_bool))
    goal = _goal_line(session_name)
    if goal:
        parts.append(goal)
    if todos_data:
        parts.extend(_format_todo_lines_safely(todos_data))
    parts.extend(render_background_process_lines())
    parts.extend(_sandbox_change_lines(session_name))
    parts.extend(memory_lines)
    return "\n".join(parts)


def _sandbox_change_lines(session_name: str) -> list[str]:
    """The one line a containment change earns, or nothing when it has not changed.

    The system prompt keeps the conversation's pinned Turn-1 verdict, so this is
    where a changed verdict is reported without invalidating the cached prompt
    prefix.

    Turn 1 pins the verdict under the session's ownership key, which in web chat
    is the chat session ID, not the display name *session_name*; the lookup has
    to use that same key or a web chat never hears of a change.
    """
    if not session_name:
        return []
    line = shell_containment_change_line(
        get_session_ownership_key(session_name), get_effective_sandbox_policy()
    )
    return [line] if line else []


def _render_worktree_and_input_lines() -> list[str]:
    """The active worktree (cleared once its directory is gone) and the input provenance."""
    lines: list[str] = []
    active_wt = get_active_worktree()
    if active_wt and not os.path.isdir(active_wt):
        set_active_worktree("")
        active_wt = ""
    if active_wt:
        lines.append(
            "- Active worktree: "
            f"{active_wt} (pass as cwd to Shell; use absolute paths for "
            "Read/Write/Edit/Grep)"
        )
    provenance = get_input_provenance()
    if provenance:
        lines.append(f"- Input: user via {provenance.render()}")
        if provenance.transcription:
            lines.append(
                "  STT transcript may be inaccurate; verify names, paths, symbols, "
                "and commands before acting."
            )
    return lines


def _format_mode_line() -> str | None:
    """Render the agent-mode line, or None outside PLAN mode."""
    if get_current_agent_mode() != AgentMode.PLAN:
        return None
    return (
        "- Active mode: PLAN (read-only — edits, shell, and delegation are "
        "blocked). Investigate, then call ExitPlanMode with your plan to resume."
    )


def _format_interactive_line(interactive_bool: bool) -> str:
    if interactive_bool:
        return "- Interactive: yes (AskUserQuestion is available)"
    # No tool names: the interactive-only tools are already absent here.
    return (
        "- Interactive: no — do not wait on user input mid-turn; there is no "
        "user to answer or approve a plan. Present any plan inline and "
        "proceed: decide based on the conversation and continue."
    )


def _goal_line(session_name: str = "") -> str:
    """The open goal as one line, or "": a store that cannot be read adds nothing."""
    try:
        # lazy: transitively heavy via internal — `tool/goal.py` imports pydantic
        # on every `import zrb`.
        from zrb.llm.capabilities.tool.goal import goal_line

        return goal_line(session_name)
    except (ImportError, KeyError, TypeError) as e:
        CFG.LOGGER.debug(f"Failed to read the open goal for live context: {e}")
        return ""


def _format_todo_lines_safely(todos_data: "dict[str, Any]") -> list[str]:
    try:
        return _format_todo_lines(todos_data)
    except Exception as e:
        CFG.LOGGER.debug(f"Failed to format todo lines for live context: {e}")
        return []


def _format_todo_lines(todos_data: "dict[str, Any]") -> list[str]:
    """Format pending/in-progress todos into display lines."""
    lines: list[str] = []
    active = [
        t
        for t in todos_data.get("todos", [])
        if t["status"] in ("pending", "in_progress")
    ]
    if not active:
        return lines
    total = todos_data["total"]
    done = todos_data["completed"]
    lines.append(f"- Todos ({done}/{total} done):")
    for t in active:
        mark = "[>]" if t["status"] == "in_progress" else "[ ]"
        lines.append(f"  {mark} [{t['id']}] {t['content']}")
    return lines


def _memory_parts(inject_memory: bool) -> list[str]:
    """This turn's memory block: the whole thing on a first turn, the delta after.

    The first turn of a conversation carries the block; a later turn carries only
    what changed since it went in, so a fact recorded mid-session reaches the
    next turn instead of waiting for compaction. Off only while
    ``LLM_MEMORY_ENABLED`` is off, and then nothing is injected: there is no
    second store to fall back to.
    """
    if not CFG.LLM_MEMORY_ENABLED:
        return []
    block = render_memory_block() if inject_memory else render_memory_delta()
    return [block] if block else []
