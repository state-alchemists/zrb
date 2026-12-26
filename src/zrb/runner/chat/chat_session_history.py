"""What a chat session's history files say: the saved-session list and a transcript.

The manager adds its live sessions on top; this module reads only what is on
disk and in the history manager.
"""

import os

from zrb.llm.capabilities.history_manager.file_history_manager import FileHistoryManager
from zrb.llm.contracts.util.history_formatter import (
    format_args,
    outcome_icon,
    render_user_prompt_content,
    truncate,
)
from zrb.llm.contracts.util.live_context_block import split_live_context
from zrb.llm.contracts.util.spoken import shown_text
from zrb.llm.contracts.util.spoken_reply import OUTPUT_TOOL_NAME, render_output_call
from zrb.llm.contracts.util.subagent_session_naming import (
    parse_delegated_session,
    subagent_history_directories,
)
from zrb.llm.contracts.util.synthetic_part import is_synthetic_user_part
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
    """The transcript of *session_name*, row by row the way the CLI replays it.

    A stored message is a request or a response, and each holds parts of
    several kinds: a request carries what the user typed beside the tool
    returns of the last turn. Each part is its own row, so a tool's output
    never reads as something the user said.
    """
    result: list[MessageListing] = []
    announced_synthetic = False
    for msg in history_manager.load(session_name):
        parts = list(getattr(msg, "parts", None) or [])
        if getattr(msg, "kind", None) == "request":
            kept = [part for part in parts if not is_synthetic_user_part(part, msg)]
            if len(kept) != len(parts) and not announced_synthetic:
                result.append(
                    _create_listing(
                        "thinking",
                        "🧠 Earlier turns were summarized to fit the window.",
                        msg,
                    )
                )
                announced_synthetic = True
            parts = kept
        for part in parts:
            listing = _create_part_listing(part, msg)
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


def _create_part_listing(part: object, msg: object) -> MessageListing | None:
    """One stored part as a transcript row; None when it has nothing to show."""
    part_kind = getattr(part, "part_kind", None)
    if getattr(part, "tool_name", None) == OUTPUT_TOOL_NAME:
        # A voice answer is the call's arguments; the return beside it only
        # says the call was processed. A call naming no reply field is no
        # answer, and a transcript has nothing to show for it.
        if part_kind != "tool-call":
            return None
        answer = render_output_call(getattr(part, "args", None))
        return None if not answer else _create_listing("assistant", answer, msg)
    if part_kind == "system-prompt":
        return None
    if part_kind in _TOOL_PART_KINDS:
        listing = _create_listing("tool_call", _get_tool_row_text(part), msg)
        detail = _get_tool_row_text(part, full=True)
        listing["detail"] = detail if detail != listing["content"] else None
        return listing
    if part_kind == "thinking":
        content = str(getattr(part, "content", "") or "").strip()
        return _create_listing("thinking", content, msg) if content else None
    if not hasattr(part, "content"):
        return None
    if getattr(msg, "kind", None) == "request":
        return _create_user_listing(part, msg)
    # History keeps the `<spoken>` markers, because speech reads the same
    # text at stop; a transcript is a screen and shows none.
    content = shown_text(str(getattr(part, "content")))
    # Nothing to show: an empty answer leaves no blank row behind it.
    return _create_listing("assistant", content, msg) if content else None


# `retry-prompt` is the deprecated part, kept so history written before
# pydantic-ai 2.60 still replays.
_TOOL_PART_KINDS = ("tool-call", "tool-return", "retry-prompt", "retry-feedback")


def _get_tool_row_text(part: object, full: bool = False) -> str:
    """A tool call, return or retry, worded as the CLI's replay words it.

    *full* is the row expanded, as Ctrl+O shows it: every argument and the
    whole return instead of their first lines.
    """
    part_kind = getattr(part, "part_kind", None)
    tool_name = getattr(part, "tool_name", None)
    tool_call_id = getattr(part, "tool_call_id", None) or "?"
    content = str(getattr(part, "content", "") or "")
    if part_kind == "tool-call":
        args = format_args(getattr(part, "args", None), full=full)
        return f"🧰 {tool_call_id} | {tool_name} {args}"
    if part_kind == "tool-return":
        icon = outcome_icon(getattr(part, "outcome", "success"))
        body = content if full else truncate(content, 200)
        shown = body.split("\n") if full else body.split("\n")[:3]
        lines = [f"    {line}" for line in shown if body.strip()]
        return "\n".join([f"🔠 {tool_call_id} | {tool_name} {icon}"] + lines)
    return f"🔄 Retry: {content if full else truncate(content, 200)}"


def _create_user_listing(part: object, msg: object) -> MessageListing | None:
    # Multimodal content is a list of text and attachment items; `str()` on it
    # would paste the attachment's bytes into the transcript.
    text = render_user_prompt_content(getattr(part, "content", ""))
    content, live_context = split_live_context(text)
    if not content and not live_context:
        return None
    listing = _create_listing("user", content, msg)
    listing["live_context"] = live_context
    return listing


def _create_listing(role: str, content: str, msg: object) -> MessageListing:
    return {
        "role": role,
        "content": content,
        "live_context": None,
        "detail": None,
        "timestamp": getattr(msg, "timestamp", None),
    }
