"""Volatile per-turn runtime state rendered into ``<live-context>``.

Injected into the latest user message rather than the cached system prompt.
Rendering also binds the ambient session and interactive-mode ``ContextVar``s
the todo tools and ``ask_user_question`` read, and clears a stale active
worktree.
"""

from __future__ import annotations

import asyncio
import os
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
    BLOCK_COMPACTION,
    BLOCK_INHERITED,
    commit_lost_context_block,
    discard_lost_context_block,
    render_memory_block,
    render_memory_delta,
)
from zrb.llm.contracts.shared.ambient_state import (
    get_active_worktree,
    get_input_provenance,
    set_active_worktree,
    set_current_tool_session,
    set_interactive_mode,
)

# Stable text for the cached system prompt explaining the <live-context> contract.
LIVE_CONTEXT_ANCHOR = (
    "Each user turn ends with a <live-context> block describing current runtime "
    "state. It is injected automatically — not written by the user. Treat the "
    "most recent <live-context> as authoritative; earlier ones are stale "
    "snapshots from when that turn was sent."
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
) -> str:
    """Render the per-turn runtime state for ``<live-context>``, wiring ambient state.

    *inject_memory* (first turn only) appends the memory block; every later turn
    carries only what changed since. *model* is accepted but unused. Async callers
    should use ``render_live_context_async``.
    """
    session_name, interactive_bool = _wire_ambient_state(ctx)
    git_lines, todos_data = _collect_git_info(_todo_manager(), session_name)
    return _render_parts(
        git_lines,
        todos_data,
        interactive_bool,
        _memory_parts(inject_memory),
        previous_live_context,
    )


async def render_live_context_async(
    ctx: AnyContext,
    model: "Any" = None,
    inject_memory: bool = False,
    previous_live_context: str | None = None,
) -> str:
    """``render_live_context`` with git and todo fetch offloaded to a thread.

    ContextVar wiring stays on the event loop so its writes land in the
    caller's context.
    """
    session_name, interactive_bool = _wire_ambient_state(ctx)
    # The memory block reads every note in the store, so it is fetched off the
    # loop beside git and the todos; it only reads ContextVars, never sets them.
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
    )


def render_carried_context() -> str:
    """The block that rides along with a compacted context.

    A compaction replaces the messages that carried the block, so it has to be
    given again, and the claims it showed are gone with those messages: `shown`
    is reset and a cue may offer one again. `ever_shown` survives that, which is
    what keeps a claim retired afterwards from slipping away unannounced.

    Rendered only: nothing is reset until `commit_carried_context`, because the
    summary this block rides in can still be refused, and a compaction that did
    not happen must not free claims the model can still read.
    """
    return render_memory_block(BLOCK_COMPACTION) or ""


def commit_carried_context(block_delivered: bool = True) -> None:
    """Apply the reset the last `render_carried_context` staged: the summary is in.

    *block_delivered* is false when the summary's cap left the block out: the
    older messages are still gone, but the block's claims never reached the
    reader and are not counted as shown.
    """
    commit_lost_context_block(block_delivered)


def discard_carried_context() -> None:
    """Drop a staged reset the compaction did not apply: its summary was not used."""
    discard_lost_context_block()


def render_inherited_context() -> str:
    """The block a sub-agent is handed, written nowhere.

    The conversation's state is the parent's: an inherited context lost nothing,
    since the parent still carries every message it had, and the sub-agent's copy
    of the block is not something the parent was shown. Writing here would clear
    the parent's `fresh` list and move its delta baseline past changes the parent
    has not seen.
    """
    return render_memory_block(BLOCK_INHERITED) or ""


def _wire_ambient_state(ctx: AnyContext) -> tuple[str, bool]:
    """Bind session and interactive-mode ContextVars; returns ``(session_name, interactive_bool)``."""
    try:
        session_name = str(ctx.input.session) if hasattr(ctx, "input") else ""
    except Exception:
        session_name = ""
    session_name = session_name.strip() or "default"
    set_current_tool_session(session_name)

    try:
        interactive_bool = bool(getattr(ctx.input, "interactive", True))
    except Exception:
        interactive_bool = True
    set_interactive_mode(interactive_bool)
    return session_name, interactive_bool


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
    # lazy: zrb internal (heavy via transitive)
    from zrb.llm.contracts.util.git import is_inside_git_dir

    if not is_inside_git_dir():
        return [], _safe_get_todos(todo_manager, session_name)

    git_timeout = CFG.LLM_GIT_CMD_TIMEOUT / 1000  # knob is in milliseconds
    with ThreadPoolExecutor(max_workers=4) as pool:
        git_futures = submit_git_queries(pool, git_timeout)
        todos_future = pool.submit(_safe_get_todos, todo_manager, session_name)
        git_lines = render_git_lines(git_futures)
        return git_lines, todos_future.result()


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
    goal = _goal_line()
    if goal:
        parts.append(goal)
    if todos_data:
        parts.extend(_format_todo_lines_safely(todos_data))
    parts.extend(render_background_process_lines())
    parts.extend(memory_lines)
    return "\n".join(parts)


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


def _goal_line() -> str:
    """The open goal as one line, or "": a store that cannot be read adds nothing."""
    try:
        # lazy: transitively heavy via internal — `tool/goal.py` imports pydantic
        # on every `import zrb`.
        from zrb.llm.capabilities.tool.goal import goal_line

        return goal_line()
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
