"""What a chat session's history files say: the saved-session list and a transcript.

The manager adds its live sessions on top; this module reads only what is on
disk and in the history manager.
"""

import os

from zrb.llm.capabilities.history_manager.file_history_manager import FileHistoryManager
from zrb.llm.contracts.util.live_context_block import split_live_context
from zrb.llm.contracts.util.spoken import shown_text
from zrb.llm.contracts.util.spoken_reply import OUTPUT_TOOL_NAME, render_output_call
from zrb.llm.contracts.util.subagent_session_naming import (
    parse_delegated_session,
    subagent_history_directories,
)
from zrb.runner.chat.chat_session import ChatSession, MessageListing, SessionListing


def scan_saved_sessions(history_dir: str | None) -> list[tuple[str, float, int]]:
    """List saved conversations from their history files, newest first.

    Returns ``(session_name, newest_mtime, file_count)`` tuples. A root `.json`
    filename is exactly the conversation's name: backups live under
    `backups/<name>/`, so a timestamp in a name is part of the name —
    `standup-2026-11-20-09-00` and `standup-2026-11-20-10-00` are two
    conversations, not one `standup` row whose transcript does not exist. A flat
    backup is indistinguishable from a live timestamp-named conversation by its
    filename, so it is listed under its exact name rather than guessed away and
    potentially hiding a real conversation. Also scans delegated sub-agent
    transcripts under ``subagent/{agent_type}/``.
    """
    if not history_dir:
        return []
    history_dir = os.path.expanduser(history_dir)
    if not os.path.isdir(history_dir):
        return []
    grouped: dict[str, list] = {}  # session name -> [max_mtime, count]
    for directory in subagent_history_directories(history_dir):
        for session_name, mtime in _scan_history_files(directory):
            slot = grouped.get(session_name)
            if slot is None:
                grouped[session_name] = [mtime, 1]
            else:
                slot[0] = max(slot[0], mtime)
                slot[1] += 1
    ranked = [(base, mt, count) for base, (mt, count) in grouped.items()]
    ranked.sort(key=lambda item: item[1], reverse=True)
    return ranked


def list_sessions(
    saved_sessions: list[tuple[str, float, int]],
    live_sessions: dict[str, ChatSession],
) -> list[SessionListing]:
    """Saved and live sessions as display rows, most recent first."""
    saved_rows = [
        _create_saved_listing(base_name, file_count, live_sessions.get(base_name))
        for base_name, _mtime, file_count in saved_sessions
    ]
    saved_names = {base_name for base_name, _, _ in saved_sessions}
    # Live sessions with no history file yet are the newest.
    unsaved_rows = [
        _create_unsaved_listing(session)
        for session_id, session in live_sessions.items()
        if session_id not in saved_names
    ]
    return unsaved_rows + saved_rows


def list_messages(
    history_manager: FileHistoryManager, session_name: str
) -> list[MessageListing]:
    """The transcript of *session_name*, minus messages with nothing to show."""
    result: list[MessageListing] = []
    for msg in history_manager.load(session_name):
        listing = _create_message_listing(msg)
        if listing is not None:
            result.append(listing)
    return result


def _scan_history_files(directory: str) -> list[tuple[str, float]]:
    try:
        entries = os.scandir(directory)
    except OSError:
        return []
    found: list[tuple[str, float]] = []
    with entries:
        for entry in entries:
            if not entry.name.endswith(".json"):
                continue
            try:
                found.append((entry.name[: -len(".json")], entry.stat().st_mtime))
            except OSError:
                continue
    return found


def _create_saved_listing(
    base_name: str, file_count: int, live_session: ChatSession | None
) -> SessionListing:
    is_active = live_session is not None
    # An active session is always a root session, even if its name matches the
    # delegated-session shape.
    delegated = None if is_active else parse_delegated_session(base_name)
    return {
        "session_id": base_name,
        "session_name": base_name,
        "is_active": is_active,
        "is_processing": live_session.is_processing if live_session else False,
        "message_count": file_count,
        "parent_session_id": delegated[0] if delegated else None,
        "agent_name": delegated[1] if delegated else None,
    }


def _create_unsaved_listing(session: ChatSession) -> SessionListing:
    return {
        "session_id": session.session_id,
        "session_name": session.session_name,
        "is_active": True,
        "is_processing": session.is_processing,
        "message_count": 0,
        "parent_session_id": None,
        "agent_name": None,
    }


def _create_message_listing(msg: object) -> MessageListing | None:
    if hasattr(msg, "kind"):
        role = "user" if getattr(msg, "kind") == "request" else "assistant"
    else:
        role = "unknown"
    content = _get_shown_content(msg)
    if content is None:
        return None
    live_context = None
    if role == "user":
        content, live_context = split_live_context(content)
    else:
        # History keeps the `<spoken>` markers, because speech reads the same
        # text at stop; a transcript is a screen and shows none.
        content = shown_text(content)
    if not content and not live_context:
        # Nothing to show: an empty answer leaves no blank row behind it.
        return None
    return {
        "role": role,
        "content": content,
        "live_context": live_context,
        "timestamp": getattr(msg, "timestamp", None),
    }


def _get_shown_content(msg: object) -> str | None:
    """A stored message's transcript text; None when it has nothing to show."""
    parts = getattr(msg, "parts", None)
    if not parts:
        return ""
    content = ""
    shown = False
    for part in parts:
        if getattr(part, "tool_name", None) == OUTPUT_TOOL_NAME:
            # A voice answer is the call's arguments; the return beside it only
            # says the call was processed. A call naming no reply field is no
            # answer, and a transcript has nothing to show for it.
            if getattr(part, "part_kind", None) == "tool-call":
                answer = render_output_call(getattr(part, "args", None))
                if answer is not None:
                    content += answer
                    shown = True
            continue
        if hasattr(part, "content"):
            content += str(getattr(part, "content"))
            shown = True
    return content if shown else None
