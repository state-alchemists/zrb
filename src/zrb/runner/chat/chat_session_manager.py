"""The chat session registry: what one conversation holds, and the history listing behind the session list.

`ChatSession` carries a session's queues, its task and its approval channel;
the singleton manager creates, finds, removes and broadcasts to it. Running a
message is `chat_session_runner`'s, and reading an approval answer is the
channel's.
"""

from __future__ import annotations

import asyncio
import inspect
import os
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, TypedDict

from zrb.config.config import CFG
from zrb.llm.capabilities.history_manager.file_history_manager import (
    FileHistoryManager,
    default_history_manager,
)
from zrb.llm.contracts.shared.agent_activity import agent_activity_registry
from zrb.llm.contracts.shared.feature_config import close_feature_sessions
from zrb.llm.contracts.shared.input_source import WEB_INPUT, InputProvenance
from zrb.llm.contracts.util.live_context_block import split_live_context
from zrb.llm.contracts.util.spoken import shown_text
from zrb.llm.contracts.util.spoken_reply import OUTPUT_TOOL_NAME, render_output_call

# Re-exported for chat_api_route.py and tests.
from zrb.llm.contracts.util.subagent_session_naming import (
    parse_delegated_session,
    subagent_history_directories,
)
from zrb.runner.chat.chat_api_uploads import cleanup_session_uploads
from zrb.util.string.name import get_random_name

# A session nobody reads or writes holds queues, a polling task and uploads.
# These bound what a long-running server keeps: a browser that never comes back
# cannot pin a session forever, and a stream nobody reads cannot grow without end.
MAX_SESSIONS = 128
SESSION_IDLE_TTL_SECONDS = 3600.0
OUTPUT_QUEUE_MAXSIZE = 1024
INPUT_QUEUE_MAXSIZE = 64

if TYPE_CHECKING:
    from collections.abc import Callable

    from zrb.llm.orchestration.task.chat.task import LLMChatTask
    from zrb.llm.presentation.ui.any_ui import AnyUI
    from zrb.runner.chat.http_chat import HTTPChatApprovalChannel


class QueuedMessage(TypedDict):
    """One entry on a session's input queue."""

    message: str
    attachments: list[str]
    source: InputProvenance | None


class StreamChunk(TypedDict):
    """One item on a session's output queue, rendered by the SSE stream."""

    text: str
    kind: str


class SessionListing(TypedDict):
    """One row of the session list, served as JSON."""

    session_id: str
    session_name: str
    is_active: bool
    is_processing: bool
    message_count: int
    parent_session_id: str | None
    agent_name: str | None


class MessageListing(TypedDict):
    """One message of a conversation, as the transcript endpoint serves it."""

    role: str
    content: str
    live_context: str | None
    # Whatever a live message carries; a message replayed from history has none.
    timestamp: object


class PendingApproval(TypedDict):
    """One tool call waiting on the user, as the approval endpoint serves it."""

    tool_call_id: str
    tool_name: str
    tool_args: dict[str, object]


class ApprovalOutcome(TypedDict, total=False):
    """What answering a pending approval did; `error` explains a refusal."""

    handled: bool
    type: str
    error: str


@dataclass
class ChatSession:
    session_id: str
    session_name: str
    llm_chat_task: LLMChatTask | None = field(default=None, repr=False)
    chat_ui: AnyUI | None = field(default=None, repr=False)
    # The web layer's channel: the route handlers drive it as well as ask it
    # for approval, so it is narrower than `AnyApprovalChannel`.
    approval_channel: HTTPChatApprovalChannel | None = field(default=None, repr=False)
    task_coroutine: asyncio.Task | None = field(default=None, repr=False)
    output_queue: asyncio.Queue[StreamChunk] = field(
        default_factory=lambda: asyncio.Queue(maxsize=OUTPUT_QUEUE_MAXSIZE)
    )
    input_queue: asyncio.Queue[QueuedMessage] = field(
        default_factory=lambda: asyncio.Queue(maxsize=INPUT_QUEUE_MAXSIZE)
    )
    is_processing: bool = False
    # `time.monotonic()` of the last read, write or run end; the idle TTL counts from it.
    last_activity: float = field(default_factory=time.monotonic)
    # SSE streams reading `output_queue` right now.
    active_streams: int = 0

    def touch(self) -> None:
        self.last_activity = time.monotonic()

    def is_evictable(self) -> bool:
        """Whether nobody is using the session: no run, no reader, no pending approval."""
        if self.is_processing or self.active_streams > 0:
            return False
        channel = self.approval_channel
        return channel is None or not channel.has_pending_approvals()


class ChatSessionManager:
    _instance: "ChatSessionManager | None" = None
    _lock = asyncio.Lock()

    def __init__(
        self,
        max_sessions: int = MAX_SESSIONS,
        session_idle_ttl_seconds: float = SESSION_IDLE_TTL_SECONDS,
    ):
        self._max_sessions = max_sessions
        self._session_idle_ttl_seconds = session_idle_ttl_seconds
        self._sessions: dict[str, ChatSession] = {}
        self._history_manager = default_history_manager()
        self._init_coros: list[asyncio.Task] = []
        # All SSE sessions share one LLMChatTask whose UI/approval/history config
        # is read at run time; held per message so one session cannot clobber
        # another's in-flight run.
        self._task_lock = asyncio.Lock()

    @classmethod
    async def get_instance(cls) -> "ChatSessionManager":
        if cls._instance is None:
            async with cls._lock:
                if cls._instance is None:
                    cls._instance = cls()
        return cls._instance

    @classmethod
    def get_instance_sync(cls) -> "ChatSessionManager":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        """Drop the singleton so the next `get_instance*()` builds a fresh one (test seam)."""
        cls._instance = None

    @property
    def task_lock(self) -> asyncio.Lock:
        """Lock serializing drives of the shared LLMChatTask (see __init__)."""
        return self._task_lock

    @property
    def history_manager(self) -> FileHistoryManager:
        return self._history_manager

    def set_history_manager(self, history_manager: FileHistoryManager):
        self._history_manager = history_manager

    def has_session(self, session_id: str) -> bool:
        return session_id in self._sessions

    @property
    def sessions(self) -> dict[str, ChatSession]:
        return self._sessions

    def get_active_tasks(self) -> list[asyncio.Task]:
        tasks = []
        for session in self._sessions.values():
            if session.task_coroutine is not None and not session.task_coroutine.done():
                tasks.append(session.task_coroutine)
        return tasks

    async def cancel_all_sessions(self) -> None:
        """Shut every session down; one that fails to clean up does not spare the rest."""
        async with self._lock:
            sessions = list(self._sessions.values())
            self._sessions.clear()
        await asyncio.gather(*(self._release_session(s) for s in sessions))

    def scan_sessions(self) -> list[tuple[str, float, int]]:
        """List saved conversations from their history files, newest first.

        Returns ``(session_name, newest_mtime, file_count)`` tuples. A root
        `.json` filename is exactly the conversation's name: backups live under
        `backups/<name>/`, so a timestamp in a name is part of the name —
        `standup-2026-11-20-09-00` and `standup-2026-11-20-10-00` are two
        conversations, not one `standup` row whose transcript does not exist.
        A pre-`backups/` flat backup is indistinguishable from a live
        timestamp-named conversation by its filename, so it is listed under its
        exact name rather than guessed away and potentially hiding a real
        conversation. Also scans delegated sub-agent transcripts under
        ``subagent/{agent_type}/``.
        """
        if not CFG.LLM_HISTORY_DIR:
            return []
        history_dir = os.path.expanduser(CFG.LLM_HISTORY_DIR)
        if not os.path.isdir(history_dir):
            return []
        grouped: dict[str, list] = {}  # session name -> [max_mtime, count]
        for directory in subagent_history_directories(history_dir):
            try:
                entries = os.scandir(directory)
            except OSError:
                continue
            with entries:
                for entry in entries:
                    if not entry.name.endswith(".json"):
                        continue
                    session_name = entry.name[: -len(".json")]
                    try:
                        mtime = entry.stat().st_mtime
                    except OSError:
                        continue
                    slot = grouped.get(session_name)
                    if slot is None:
                        grouped[session_name] = [mtime, 1]
                    else:
                        if mtime > slot[0]:
                            slot[0] = mtime
                        slot[1] += 1
        ranked = [(base, mt, count) for base, (mt, count) in grouped.items()]
        ranked.sort(key=lambda item: item[1], reverse=True)
        return ranked

    def get_sessions_count(self) -> int:
        return len(self._session_listing())

    def get_sessions(
        self, page: int = 1, limit: int | None = None
    ) -> list[SessionListing]:
        if limit is None:
            limit = CFG.WEB_SESSION_PAGE_SIZE
        # Both values can come from settings or a query string; neither has a
        # lower bound there. A non-positive limit would otherwise slice with a
        # negative step and report an empty page.
        page = max(1, page)
        limit = max(1, limit)
        listing = self._session_listing()
        start = (page - 1) * limit
        return listing[start : start + limit]

    async def create_session(
        self,
        session_id: str | None = None,
        session_name: str | None = None,
        llm_chat_task: LLMChatTask | None = None,
        chat_ui: AnyUI | None = None,
        approval_channel: HTTPChatApprovalChannel | None = None,
    ) -> ChatSession:
        evicted: list[ChatSession] = []
        async with self._lock:
            if session_id is None:
                session_id = get_random_name()
            if session_id in self._sessions:
                return self._sessions[session_id]
            evicted = self._pop_evictable_sessions()
            final_name = session_name if session_name else session_id
            session = ChatSession(
                session_id=session_id,
                session_name=final_name,
                llm_chat_task=llm_chat_task,
                chat_ui=chat_ui,
                approval_channel=approval_channel,
            )
            self._sessions[session_id] = session
        await asyncio.gather(*(self._release_session(s) for s in evicted))
        return session

    def get_session(self, session_id: str) -> ChatSession | None:
        session = self._sessions.get(session_id)
        if session is not None:
            session.touch()
        return session

    async def remove_session(self, session_id: str) -> bool:
        async with self._lock:
            session = self._sessions.pop(session_id, None)
        if session is None:
            return False
        await self._release_session(session)
        return True

    def get_messages(self, session_id: str) -> list[MessageListing]:
        session = self._sessions.get(session_id)
        session_name = session.session_name if session else session_id
        messages = self._history_manager.load(session_name)
        result: list[MessageListing] = []
        for msg in messages:
            if hasattr(msg, "kind"):
                role = "user" if msg.kind == "request" else "assistant"
            else:
                role = "unknown"
            content = _shown_content(msg)
            if content is None:
                continue
            live_context = None
            if role == "user":
                content, live_context = split_live_context(content)
            else:
                # History keeps the `<spoken>` markers, because speech reads the
                # same text at stop; a transcript is a screen and shows none.
                content = shown_text(content)
            if not content and not live_context:
                # Nothing to show: an empty answer leaves no blank row behind it.
                continue
            result.append(
                {
                    "role": role,
                    "content": content,
                    "live_context": live_context,
                    "timestamp": getattr(msg, "timestamp", None),
                }
            )
        return result

    async def broadcast(self, session_id: str, text: str, kind: str = "text") -> bool:
        session = self._sessions.get(session_id)
        if session is None:
            return False
        session.touch()
        chunk: StreamChunk = {"text": text, "kind": kind}
        if session.output_queue.full():
            # Nobody is reading fast enough (or at all): keep the newest output.
            session.output_queue.get_nowait()
        session.output_queue.put_nowait(chunk)
        return True

    async def send_input(
        self,
        session_id: str,
        text: str,
        attachments: "list[str] | None" = None,
        source: InputProvenance | None = WEB_INPUT,
    ) -> bool:
        """Queue a message for the session's runner; `asyncio.QueueFull` when its backlog is full."""
        session = self._sessions.get(session_id)
        if session is None:
            return False
        session.touch()
        session.input_queue.put_nowait(
            {"message": text, "attachments": attachments or [], "source": source}
        )
        return True

    def set_processing(self, session_id: str, is_processing: bool) -> bool:
        session = self._sessions.get(session_id)
        if session is None:
            return False
        session.touch()
        session.is_processing = is_processing
        return True

    def has_pending_approvals(self, session_id: str) -> bool:
        session = self._sessions.get(session_id)
        if session is None or session.approval_channel is None:
            return False
        return session.approval_channel.has_pending_approvals()

    def get_pending_approvals(self, session_id: str) -> list[PendingApproval]:
        session = self._sessions.get(session_id)
        if session is None or session.approval_channel is None:
            return []
        return session.approval_channel.get_pending_approvals()

    def is_waiting_for_edit(self, session_id: str) -> bool:
        session = self._sessions.get(session_id)
        if session is None or session.approval_channel is None:
            return False
        return session.approval_channel.is_waiting_for_edit()

    def get_editing_args(self, session_id: str) -> dict[str, object] | None:
        session = self._sessions.get(session_id)
        if session is None or session.approval_channel is None:
            return None
        return session.approval_channel.get_editing_args()

    def handle_approval_response(
        self,
        session_id: str,
        response: object,
        is_json: bool = False,
        tool_call_id: str | None = None,
    ) -> ApprovalOutcome:
        session = self._sessions.get(session_id)
        if session is None or session.approval_channel is None:
            return {"handled": False, "error": "Session or approval channel not found"}
        approval_channel = session.approval_channel
        if is_json or approval_channel.is_waiting_for_edit():
            if is_json:
                if not isinstance(response, dict):
                    return {"handled": False, "error": "Arguments must be an object"}
                handled = approval_channel.handle_edit_response_obj(
                    response, tool_call_id=tool_call_id
                )
            else:
                if not isinstance(response, str):
                    return {"handled": False, "error": "Response must be text"}
                handled = approval_channel.handle_edit_response(
                    response, tool_call_id=tool_call_id
                )
            if handled:
                return {"handled": True, "type": "edit"}
            if is_json:
                # No edit slot consumed the args; handle_response cannot parse a
                # dict and would deny the pending approval.
                return {"handled": False, "error": "No pending edit request"}
        if approval_channel.has_pending_approvals():
            handled = approval_channel.handle_response(
                response, tool_call_id=tool_call_id
            )
            return {"handled": handled, "type": "approval"}
        return {"handled": False, "error": "No pending approvals"}

    def _pop_evictable_sessions(self) -> list[ChatSession]:
        """Unregister the idle sessions a new one makes room by: past the TTL, then oldest over the cap."""
        now = time.monotonic()
        evicted = [
            session
            for session in self._sessions.values()
            if session.is_evictable()
            and now - session.last_activity > self._session_idle_ttl_seconds
        ]
        remaining = len(self._sessions) - len(evicted)
        if remaining >= self._max_sessions:
            expiring = {session.session_id for session in evicted}
            oldest_first = sorted(
                (
                    session
                    for session in self._sessions.values()
                    if session.is_evictable() and session.session_id not in expiring
                ),
                key=lambda session: session.last_activity,
            )
            evicted += oldest_first[: remaining - self._max_sessions + 1]
        for session in evicted:
            del self._sessions[session.session_id]
        return evicted

    async def _release_session(self, session: ChatSession) -> None:
        """Cancel the session's run and release everything it owns; each step is isolated."""
        session_id = session.session_id
        task = session.task_coroutine
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        steps = (
            lambda: agent_activity_registry.clear(session_id=session_id),
            lambda: close_feature_sessions(session_id),
            lambda: _clear_live_subagents(session_id),
            lambda: _cancel_background_shells(session_id),
            lambda: cleanup_session_uploads(session_id),
        )
        outcomes = await asyncio.gather(
            *(_run_release_step(step) for step in steps), return_exceptions=True
        )
        for outcome in outcomes:
            if isinstance(outcome, Exception):
                CFG.LOGGER.warning(
                    f"Session {session_id!r} cleanup failed: {outcome!r}"
                )

    def _session_listing(self) -> list[SessionListing]:
        """History + active sessions as display dicts, most recent first."""
        listing: list[SessionListing] = []
        seen: set[str] = set()
        for base_name, _mtime, file_count in self.scan_sessions():
            seen.add(base_name)
            is_active = base_name in self._sessions
            # An active session is always a root session, even if its name
            # matches the delegated-session shape.
            delegated = None if is_active else parse_delegated_session(base_name)
            listing.append(
                {
                    "session_id": base_name,
                    "session_name": base_name,
                    "is_active": is_active,
                    "is_processing": (
                        self._sessions[base_name].is_processing if is_active else False
                    ),
                    "message_count": file_count,
                    "parent_session_id": delegated[0] if delegated else None,
                    "agent_name": delegated[1] if delegated else None,
                }
            )
        # Active sessions with no history file yet are the newest.
        extras: list[SessionListing] = [
            {
                "session_id": session_id,
                "session_name": session.session_name,
                "is_active": True,
                "is_processing": session.is_processing,
                "message_count": 0,
                "parent_session_id": None,
                "agent_name": None,
            }
            for session_id, session in self._sessions.items()
            if session_id not in seen
        ]
        return extras + listing


async def _run_release_step(step: "Callable[[], object]") -> None:
    """Run one release step, which may be plain or a coroutine."""
    result = step()
    if inspect.isawaitable(result):
        await result


async def _clear_live_subagents(session_id: str) -> None:
    # lazy: transitively heavy via internal — live_session.py imports
    # run_agent, which pulls in pydantic_ai.
    from zrb.llm.orchestration.subagent.live_session import (
        live_subagent_session_registry,
    )

    live_subagent_session_registry.clear(session_id=session_id)


async def _cancel_background_shells(session_id: str) -> None:
    # Background shells outlive a message; this is their only cleanup.
    # Keyed by session_id: session_name is not unique.
    # lazy: transitively heavy via internal — shell_background.py stays off load path
    from zrb.llm.capabilities.tool.shell.background import (
        get_shell_background_registry,
    )

    await get_shell_background_registry().cancel_for_session(session_id)


def _shown_content(msg: object) -> str | None:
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
            part_content = getattr(part, "content")
            if isinstance(part_content, str):
                content += part_content
            else:
                content += str(part_content)
            shown = True
    return content if shown else None
