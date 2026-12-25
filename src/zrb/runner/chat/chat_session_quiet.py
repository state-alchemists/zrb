"""A web conversation's quiet spell and its end, as the lifecycle hooks see them.

The terminal chat fires `Idle` when its queue has sat quiet and `SessionEnd`
once at quit. A web server has neither: its conversations share one
`LLMChatTask` that is driven per message, so no queue idles and nothing quits
per conversation. Without these two events a hook that holds work for later (the
memory reviewer's waiting turns) never hears that the conversation went quiet or
ended, and its last batch is lost with the process.

This module gives each `ChatSession` both events, on the hook manager the session
keeps across its messages (`ChatSession.hook_manager`), each under the session's
own `current_chat_session_id`, so a hook that files work under the ownership key
finds exactly this conversation's. It is a timer and two event fires, not the
terminal's idle path: that path also compacts the history, and compacting needs
the UI and the inner task a web conversation only has while a message runs.
"""

from __future__ import annotations

import asyncio
import time
from typing import TYPE_CHECKING

from zrb.config.config import CFG
from zrb.llm.capabilities.hook.contracts.types import HookEvent
from zrb.llm.contracts.shared.ambient_state import current_chat_session_id
from zrb.util.contextvar_scope import scoped

if TYPE_CHECKING:
    from zrb.runner.chat.chat_session import ChatSession


def mark_turn_finished(session: "ChatSession", now: float) -> None:
    """Note that *session* just finished a message, so a new quiet spell starts."""
    session.last_turn_finished_at = now


def is_session_quiet(session: "ChatSession", now: float) -> bool:
    """Whether *session* is due its one `Idle` for the quiet spell it is in.

    The terminal's rule, moved onto the monotonic clock the caller passes in:
    `LLM_IDLE_COMPACTION_DELAY_MINUTES` after the last finished message (`0`
    turns it off), once per spell, and never before the first message.
    """
    delay_minutes = CFG.LLM_IDLE_COMPACTION_DELAY_MINUTES
    finished = session.last_turn_finished_at
    if delay_minutes <= 0 or finished is None or session.hook_manager is None:
        return False
    if finished == session.idle_offered_for:
        return False
    return now - finished >= delay_minutes * 60


async def fire_session_idle(session: "ChatSession") -> None:
    """Fire `Idle` for *session*, once for the spell, under its own conversation.

    The hooks it starts run in the background, so the conversation's next
    message is not held for a review: the next message's end settles them.
    """
    session.idle_offered_for = session.last_turn_finished_at
    manager = session.hook_manager
    if manager is None:
        return
    with scoped(current_chat_session_id, session.session_id):
        await manager.execute_hooks(
            HookEvent.IDLE, {"quiet_minutes": CFG.LLM_IDLE_COMPACTION_DELAY_MINUTES}
        )


async def fire_session_end(session: "ChatSession") -> None:
    """Fire `SessionEnd` for *session* and wait out what it started.

    Called when the conversation is released: removed, evicted, or the server
    shutting down. It runs under *session*'s id and no other. Firing the event is
    bounded by the terminal quit's `HOOKS_EXIT_TIMEOUT`; the drain that follows
    gets what is left of it, but the manager extends the drain to a pending
    agent hook's own timeout, as at the terminal quit, so a memory review the
    event flushed can finish. That wait can be long, so the session manager runs
    this detached from the request that released the session. Once is all it
    needs: the manager is dropped from the session afterwards.

    A manager the session shares with its task's other conversations is not
    drained or shut down here: that would cancel their pending hooks too. The
    server's shutdown drains it once.
    """
    manager = session.hook_manager
    if manager is None:
        return
    session.hook_manager = None
    budget = CFG.HOOKS_EXIT_TIMEOUT / 1000
    deadline = time.monotonic() + budget
    with scoped(current_chat_session_id, session.session_id):
        try:
            await asyncio.wait_for(
                manager.execute_hooks(
                    HookEvent.SESSION_END, {"reason": "exit"}, source="other"
                ),
                timeout=budget,
            )
        except asyncio.TimeoutError:
            CFG.LOGGER.warning(
                f"A SessionEnd hook of web session {session.session_id!r} "
                "was still running at release; cancelling it."
            )
        if not session.owns_hook_manager:
            return
        remaining = deadline - time.monotonic()
        if remaining > 0:
            await manager.shutdown(drain=True, drain_seconds=remaining)
        else:
            await manager.shutdown()
