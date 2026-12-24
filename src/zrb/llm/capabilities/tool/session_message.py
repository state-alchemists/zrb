"""The main agent's tools for messaging other zrb chat sessions (ADR-0091).

`ListSessions` reads the presence records; `SendMessageToSession` leaves a file
in the target conversation's inbox. The sender's name is the session this run
belongs to, read from ambient state, never an argument the model could set.
A reply arrives later as a message to this session, not as the call's result.
"""

from __future__ import annotations

import os
import time
from typing import Annotated

from pydantic import Field

from zrb.llm.capabilities.permission import Capability, tag
from zrb.llm.capabilities.session_message.store import (
    SessionMessage,
    SessionPresence,
    count_pending,
    find_presence,
    post_message,
    read_presences,
    resolve_forward,
)
from zrb.llm.capabilities.tool.purpose import Purpose
from zrb.llm.contracts.shared.ambient_state import get_current_tool_session
from zrb.util.string.name import get_conversation_key
from zrb.util.todo.duration import format_duration


def create_list_sessions_tool():
    async def list_sessions(purpose: Purpose = "") -> str:
        """List the other zrb chat sessions on this machine you can message.

        Each line gives the session's name, whether it is running now, the
        directory it works in, and when it was last active. An offline session
        still receives a message: it waits until that conversation is opened.
        """
        own_key = get_conversation_key(get_current_tool_session())
        others = [p for p in read_presences() if p.key != own_key]
        if not others:
            return "No other zrb chat session has been open on this machine."
        now = time.time()
        return "\n".join(_format_presence(presence, now) for presence in others)

    list_sessions.__name__ = "ListSessions"
    tag(list_sessions, Capability.META)
    return list_sessions


def create_send_message_to_session_tool():
    async def send_message_to_session(
        session: Annotated[
            str,
            Field(description="The session's name, as ListSessions shows it."),
        ],
        message: Annotated[str, Field(description="What to tell that session.")],
        purpose: Purpose = "",
    ) -> str:
        """Send a message to another zrb chat session on this machine.

        It reaches the other session's agent as a message from this session,
        never as its user's words. A running session reads it at its next model
        request, an idle one starts a turn for it, and an offline one reads it
        when that conversation is next opened. Any reply comes back as a
        message to you, not as this call's result.
        """
        sender_name = get_current_tool_session()
        target_key, saved_as = resolve_forward(session)
        if target_key == get_conversation_key(sender_name):
            return "[SYSTEM SUGGESTION] That is this session; there is nobody else to tell."
        target = find_presence(target_key)
        if target is None and not saved_as:
            return _format_unknown_session(session, sender_name)
        if not message.strip():
            return "[SYSTEM SUGGESTION] The message is empty; say what the session should know."
        current_name = target.name if target is not None else saved_as
        post_message(
            target_key,
            SessionMessage(
                sender_key=get_conversation_key(sender_name),
                sender_name=sender_name,
                sender_cwd=os.getcwd(),
                sent_at=time.time(),
                text=message,
            ),
        )
        # Named as it is now, so the sender writes to that name next time.
        renamed = f" ({session} was saved as {current_name})" if saved_as else ""
        if target is not None and target.is_live():
            return (
                f"Message sent to session {current_name}{renamed}; it is running "
                "and reads it within a few seconds. A reply, if any, arrives as a "
                "message."
            )
        return (
            f"Message left for session {current_name}{renamed}; it is not "
            "running, so the message waits until that conversation is opened "
            "again."
        )

    send_message_to_session.__name__ = "SendMessageToSession"
    tag(send_message_to_session, Capability.META)
    return send_message_to_session


def _format_presence(presence: SessionPresence, now: float) -> str:
    state = "live" if presence.is_live(now) else "offline"
    ago = format_duration(max(0, int(now - presence.last_active_at)))
    waiting = count_pending(presence.key)
    pending = f", {waiting} message(s) unread" if waiting else ""
    return (
        f"- {presence.name} ({state}, in {presence.cwd}, last active {ago} ago"
        f"{pending})"
    )


def _format_unknown_session(session: str, sender_name: str) -> str:
    own_key = get_conversation_key(sender_name)
    names = [p.name for p in read_presences() if p.key != own_key]
    known = ", ".join(names[:10]) if names else "none"
    return (
        f"[SYSTEM SUGGESTION] No session named {session!r} has been open on this "
        f"machine. Known sessions: {known}. Call ListSessions for details."
    )
