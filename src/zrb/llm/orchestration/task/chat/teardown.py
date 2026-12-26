"""Releasing what an interactive chat holds, while its event loop is still alive.

The steps release process-global singletons: the session's hook manager, the
LSP servers, the hook executor's worker threads, and the shell and delegation
registries. They run here rather than from an `atexit` backstop because that
runs too late for a graceful shutdown.

Interactive only. The web/SSE runner reuses the non-interactive path per
message, and tearing that down would kill work another session still needs.
"""

from __future__ import annotations

import asyncio
import time
from typing import TYPE_CHECKING

from zrb.config.config import CFG
from zrb.context.any_context import zrb_print
from zrb.llm.capabilities.hook.contracts.types import HookEvent
from zrb.llm.capabilities.hook.execution import executor as hook_executor
from zrb.llm.capabilities.hook.manager import hook_manager
from zrb.llm.capabilities.lsp.manager.manager import lsp_manager
from zrb.llm.capabilities.tool.delegate.background import get_background_registry
from zrb.llm.capabilities.tool.shell.background import get_shell_background_registry
from zrb.llm.contracts.shared.ambient_state import (
    get_current_tool_session,
    get_session_ownership_key,
)
from zrb.llm.contracts.shared.feature_config import close_feature_sessions
from zrb.llm.orchestration.subagent.live_session import live_subagent_session_registry
from zrb.llm.orchestration.task.chat.conversation_wiring import get_conversation_wiring
from zrb.util.async_thread import run_in_daemon
from zrb.util.cli.style import stylize_muted

if TYPE_CHECKING:
    from collections.abc import Callable

    from zrb.llm.capabilities.hook.manager import HookManager
    from zrb.llm.orchestration.task.chat.task import LLMChatTask

# How long a feature gets to close at exit before it is left to the process.
_FEATURE_CLOSE_SECONDS = 3.0

# The part of the quit's hook budget kept for cancelled hooks to stop in: a
# command hook's process tree is killed in its cancel handler. Kept even when
# SessionEnd spent the budget, so the quit can overrun it by this much at most.
_CANCEL_GRACE_SECONDS = 0.5


async def release_chat_resources(llm_chat_task: "LLMChatTask") -> None:
    """Release every process-global resource an interactive chat holds.

    Held against one cancellation: a Ctrl+C cancels the main task, and cutting
    this short would strand language servers and detached hooks, so the first
    is re-raised once the last step ends. A second is the person asking again
    to leave now: the release is cancelled where it stands and the process
    goes. Every store write is an atomic replace, so a cut leaves no half-written
    file, and the memory review it stops keeps its turns queued on disk.
    """
    release = asyncio.ensure_future(_release_all(llm_chat_task))
    cancellation: asyncio.CancelledError | None = None
    while not release.done():
        try:
            await asyncio.shield(release)
        except asyncio.CancelledError as exc:
            if cancellation is not None:
                release.cancel()
                raise
            cancellation = exc
    release.result()
    if cancellation is not None:
        raise cancellation


async def settle_background_hooks(
    llm_chat_task: "LLMChatTask",
    drain_seconds: float | None = None,
    drain_cap_seconds: float | None = None,
    on_drain: "Callable[[list[str]], None] | None" = None,
    grace_seconds: float = 2.0,
) -> list[str]:
    """Settle this run's detached (``async: true``) hooks.

    Detached hooks sit in their own process group, so nothing else reaps them.
    ``drain=True`` lets just-dispatched hooks finish, for up to *drain_seconds*
    (the hook manager's default when ``None``, extended to a pending agent hook's
    own timeout but never past *drain_cap_seconds*), before stragglers are
    cancelled; their names are returned.
    A web conversation's run settles the conversation's own manager, and leaves
    a manager shared by every conversation alone: its pending hooks may belong
    to another conversation, so the session manager settles it once at the end.
    Otherwise it is the task's active one, falling back to the module singleton
    when no per-run manager was created, matching ``run_agent``.
    """
    manager = _select_hook_manager(llm_chat_task)
    if manager is None:
        return []
    try:
        return await manager.shutdown(
            grace_seconds=grace_seconds,
            drain=True,
            drain_seconds=drain_seconds,
            drain_cap_seconds=drain_cap_seconds,
            on_drain=on_drain,
        )
    except Exception as e:
        CFG.LOGGER.debug(f"Background-hook shutdown at teardown failed: {e}")
        return []


def _select_hook_manager(llm_chat_task: "LLMChatTask") -> "HookManager | None":
    """The manager whose detached hooks this run settles, or `None` for none.

    A web conversation's run settles the conversation's own manager, and leaves
    a manager shared by every conversation alone. Otherwise it is the task's
    active one, falling back to the module singleton.
    """
    wiring = get_conversation_wiring()
    if wiring is not None and not wiring.owns_hook_manager:
        return None
    active = (
        llm_chat_task.active_hook_manager if wiring is None else wiring.hook_manager
    )
    return active if active is not None else hook_manager


async def _release_all(llm_chat_task: "LLMChatTask") -> None:
    # One budget for every hook this quit waits on: SESSION_END, then the
    # detached hooks still running. Summed per-stage limits let one slow
    # SessionEnd hook hold the terminal for its own timeout (600 s).
    deadline = time.monotonic() + CFG.HOOKS_EXIT_TIMEOUT / 1000
    await _fire_session_end(llm_chat_task, deadline)
    # A feature's close can block for good, so it runs off this thread.
    await _close_feature_sessions(deadline)
    await _shutdown_language_servers()
    # Reap background subprocesses while the loop is alive; otherwise their
    # exit logs "Loop <...> that handles pid N is closed". Before the hook
    # drain, the one step a second Ctrl+C cuts: the shells and sub-agents sit
    # in their own process group, and nothing else would stop them.
    await _cancel_background_work()
    # Settle detached hooks before releasing the worker pool, so their
    # cancellation handlers can kill process trees that sit in their own
    # process group and never see the terminal's Ctrl+C.
    await _settle_hooks_at_quit(llm_chat_task, _seconds_left(deadline))
    _shutdown_hook_executor()
    # Nothing runs after this, so the manager is cleared: a second teardown
    # would otherwise fire SESSION_END on a run that has already ended.
    llm_chat_task.active_hook_manager = None


async def _settle_hooks_at_quit(llm_chat_task: "LLMChatTask", seconds: float) -> None:
    """Settle the detached hooks within *seconds*, and say what that meant.

    The settle fits the budget: a person is waiting on the prompt, and an agent
    hook's own timeout (a memory review's is minutes) must not replace it. The
    grace the cancelled stragglers get to stop is taken out of *seconds* while
    any is left, and never dropped to nothing: a cancel handler (a command
    hook's process-tree kill) runs only when the loop turns, and a grace of 0
    returns before it does. The wait ends as soon as the cancels finish, in
    milliseconds, so the grace is a ceiling, not a cost. A memory review cut
    here keeps its turns queued on disk.
    A one-shot `zrb llm chat` settles through `settle_background_hooks` instead,
    uncapped, because nobody is waiting there.
    """
    grace = _CANCEL_GRACE_SECONDS
    drain = max(0.0, seconds - grace)
    abandoned = await settle_background_hooks(
        llm_chat_task,
        drain_seconds=drain,
        drain_cap_seconds=drain,
        grace_seconds=grace,
        on_drain=lambda pending: _say(
            f"Finishing {_join(pending)}; press Ctrl+C twice to leave now."
        ),
    )
    if abandoned:
        _say(f"Stopped before finishing: {_join(abandoned)}.")


def _say(text: str) -> None:
    """One muted line on the terminal the chat just left."""
    zrb_print(stylize_muted(text), plain=True)


def _join(names: list[str]) -> str:
    return ", ".join(names)


async def _fire_session_end(llm_chat_task: "LLMChatTask", deadline: float) -> None:
    """Fire SESSION_END once, within what is left of the exit budget.

    `run_agent` fires only STOP per turn, so this is the session's one terminal
    event. Every exit cause funnels through here, which is why it is "other".
    """
    if llm_chat_task.active_hook_manager is None:
        return
    try:
        await asyncio.wait_for(
            llm_chat_task.active_hook_manager.execute_hooks(
                HookEvent.SESSION_END,
                {"reason": "exit"},
                source="other",
            ),
            timeout=_seconds_left(deadline),
        )
    except asyncio.TimeoutError:
        CFG.LOGGER.warning(
            "A SessionEnd hook was still running at exit; cancelling it."
        )
    except Exception:
        CFG.LOGGER.debug("SESSION_END hook raised at teardown", exc_info=True)


async def _close_feature_sessions(deadline: float) -> None:
    """Close this session's features before the loop goes, off its thread.

    Their closes are synchronous and block for good more readily than most
    calls: a wedged audio device holds a stream's stop, a model being unloaded
    holds the backend behind it. Run on the loop's thread, that also freezes the
    rest of the quit, and Ctrl+C is only handled back in Python, so the process
    reads as hung. One still going at the deadline is logged and left to the
    process.
    """
    try:
        await asyncio.wait_for(
            run_in_daemon(
                close_feature_sessions,
                get_session_ownership_key(),
                name="zrb-close-features",
            ),
            timeout=min(_FEATURE_CLOSE_SECONDS, _seconds_left(deadline)),
        )
    except asyncio.TimeoutError:
        CFG.LOGGER.warning(
            "A feature was still closing at exit; leaving it to the process."
        )
    except Exception:
        CFG.LOGGER.debug("Closing feature sessions failed", exc_info=True)


async def _shutdown_language_servers() -> None:
    try:
        await lsp_manager.shutdown_all()
    except Exception as e:
        CFG.LOGGER.debug(f"LSP shutdown at session end failed: {e}")


async def _cancel_background_work() -> None:
    """Kill the background shells and delegation sub-agents this quit owns."""
    session_key = get_session_ownership_key(get_current_tool_session())
    try:
        # Every shell this process started, not one session's: a background
        # shell carries the web session that started it and "" for an
        # interactive one, so an interactive quit owns them all. The delegation
        # registry below is keyed for the opposite reason, and says so.
        await get_shell_background_registry().cancel_all()
    except Exception as e:
        CFG.LOGGER.debug(f"Background-shell teardown at session end failed: {e}")
    try:
        # This session's own handles only: the registry is process-wide, and
        # another chat session's delegation must outlive this one's exit.
        get_background_registry().cancel_all(session_key)
        # A live sub-agent's continuations are tasks of their own: cancel them,
        # or they keep running turns for a session that is gone.
        live_subagent_session_registry.clear(session_key)
    except Exception as e:
        CFG.LOGGER.debug(f"Background-delegation teardown at session end failed: {e}")


def _shutdown_hook_executor() -> None:
    try:
        hook_executor.shutdown_hook_executor(wait=False)
    except Exception as e:
        CFG.LOGGER.debug(f"Hook-executor shutdown at session end failed: {e}")


def _seconds_left(deadline: float) -> float:
    return max(0.0, deadline - time.monotonic())
