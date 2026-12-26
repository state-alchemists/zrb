"""The chat session registry: creates, finds, evicts and broadcasts to sessions.

What a session holds is `chat_session`'s, the history behind the session list is
`chat_session_history`'s, running a message is `chat_session_runner`'s and reading
an approval answer is the channel's.
"""

from __future__ import annotations

import asyncio
import inspect
import time
from typing import TYPE_CHECKING

from zrb.config.config import CFG
from zrb.llm.capabilities.history_manager.file_history_manager import (
    FileHistoryManager,
    default_history_manager,
)
from zrb.llm.contracts.shared.agent_activity import agent_activity_registry
from zrb.llm.contracts.shared.feature_config import close_feature_sessions
from zrb.llm.contracts.shared.input_source import WEB_INPUT, InputProvenance
from zrb.runner.chat.chat_api_uploads import cleanup_session_uploads
from zrb.runner.chat.chat_session import (
    MAX_SESSIONS,
    SESSION_IDLE_TTL_SECONDS,
    ApprovalOutcome,
    ChatSession,
    MessageListing,
    PendingApproval,
    SessionListing,
    StreamChunk,
)
from zrb.runner.chat.chat_session_history import (
    list_messages,
    list_sessions,
    scan_saved_sessions,
)
from zrb.runner.chat.chat_session_quiet import fire_session_end
from zrb.util.string.name import get_random_name

if TYPE_CHECKING:
    from collections.abc import Callable

    from zrb.llm.capabilities.hook.manager import HookManager
    from zrb.llm.orchestration.task.chat.task import LLMChatTask
    from zrb.llm.presentation.ui.any_ui import AnyUI
    from zrb.runner.chat.http_chat import HTTPChatApprovalChannel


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
        # All SSE sessions share one LLMChatTask whose UI/approval/history config
        # is read at run time; held per message so one session cannot clobber
        # another's in-flight run.
        self._task_lock = asyncio.Lock()
        # Detached SessionEnd flushes of released sessions. A flush can run as
        # long as a memory review does, so the request that released the session
        # does not wait for it; the shutdown does (`settle_session_ends`).
        self._session_end_tasks: set[asyncio.Task] = set()
        # Hook managers configured on a chat task, which every conversation of
        # that task uses: no conversation owns one, so none shuts it down at its
        # release; the server's shutdown does, once (`cancel_all_sessions`).
        self._shared_hook_managers: list[HookManager] = []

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
        """Shut every session down; one that fails to clean up does not spare the rest.

        Waits for every SessionEnd flush, including those of sessions released
        earlier, so a server stop lets the memory reviews finish like a quit does,
        then drains the shared hook managers, whose hooks no session settled.
        """
        async with self._lock:
            sessions = list(self._sessions.values())
            self._sessions.clear()
        await asyncio.gather(*(self._release_session(s) for s in sessions))
        await self.settle_session_ends()
        await self._shutdown_shared_hook_managers()

    def share_hook_manager(
        self,
        hook_manager: "HookManager",
        hook_factories: "list[Callable[[HookManager], None]]",
    ) -> None:
        """Record a chat task's configured *hook_manager*, which its conversations share.

        The task's *hook_factories* run on it the first time only: every
        conversation of the task reaches it, and a second run would register
        their hooks twice.
        """
        if any(shared is hook_manager for shared in self._shared_hook_managers):
            return
        for factory in hook_factories:
            factory(hook_manager)
        self._shared_hook_managers.append(hook_manager)

    async def _shutdown_shared_hook_managers(self) -> None:
        shared, self._shared_hook_managers = self._shared_hook_managers, []
        drain_seconds = CFG.HOOKS_EXIT_TIMEOUT / 1000
        # One failing shutdown does not spare the others; each outcome is logged.
        outcomes = await asyncio.gather(
            *(
                hook_manager.shutdown(drain=True, drain_seconds=drain_seconds)
                for hook_manager in shared
            ),
            return_exceptions=True,
        )
        for outcome in outcomes:
            if isinstance(outcome, BaseException):
                CFG.LOGGER.warning(f"Shared hook manager shutdown failed: {outcome!r}")

    async def settle_session_ends(self) -> None:
        """Wait for the SessionEnd flushes still running in the background."""
        pending = list(self._session_end_tasks)
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    def scan_sessions(self) -> list[tuple[str, float, int]]:
        """List saved conversations from their history files, newest first.

        Returns ``(session_name, newest_mtime, file_count)`` tuples; see
        `scan_saved_sessions` for how a file name maps to a conversation.
        """
        return scan_saved_sessions(CFG.LLM_HISTORY_DIR)

    def get_sessions_count(self) -> int:
        return len(self._list_sessions())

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
        listing = self._list_sessions()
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
        return list_messages(self._history_manager, session_name)

    async def broadcast(
        self,
        session_id: str,
        text: str,
        kind: str = "text",
        detail: str | None = None,
    ) -> bool:
        session = self._sessions.get(session_id)
        if session is None:
            return False
        session.touch()
        chunk: StreamChunk = {"text": text, "kind": kind}
        if detail is not None:
            chunk["detail"] = detail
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
            # The conversation's last word to its hooks, under its own id: a
            # memory review still waiting for a batch is read now, not lost.
            # Detached: the review can outlast the request that released it.
            lambda: self._detach_session_end(session),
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

    def _detach_session_end(self, session: ChatSession) -> None:
        """Fire and drain *session*'s SessionEnd in a task nobody awaits inline."""
        task = asyncio.ensure_future(fire_session_end(session))
        self._session_end_tasks.add(task)
        task.add_done_callback(
            lambda done: self._on_session_end_done(session.session_id, done)
        )

    def _on_session_end_done(self, session_id: str, task: asyncio.Task) -> None:
        self._session_end_tasks.discard(task)
        if task.cancelled():
            return
        error = task.exception()
        if error is not None:
            CFG.LOGGER.warning(f"Session {session_id!r} cleanup failed: {error!r}")

    def _list_sessions(self) -> list[SessionListing]:
        """History + active sessions as display dicts, most recent first."""
        return list_sessions(self.scan_sessions(), self._sessions)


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
    from zrb.llm.capabilities.tool.shell.background import get_shell_background_registry

    await get_shell_background_registry().cancel_for_session(session_id)
