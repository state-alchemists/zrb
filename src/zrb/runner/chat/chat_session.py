"""What one chat conversation holds: its queues, task and approval channel.

`ChatSessionManager` creates, finds and removes these; the TypedDicts are the
shapes the manager hands to the routes.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, NotRequired, TypedDict

from zrb.llm.contracts.shared.input_source import InputProvenance

# A session nobody reads or writes holds queues, a polling task and uploads.
# These bound what a long-running server keeps: a browser that never comes back
# cannot pin a session forever, and a stream nobody reads cannot grow without end.
MAX_SESSIONS = 128
SESSION_IDLE_TTL_SECONDS = 3600.0
OUTPUT_QUEUE_MAXSIZE = 1024
INPUT_QUEUE_MAXSIZE = 64

if TYPE_CHECKING:
    from zrb.llm.capabilities.hook.manager import HookManager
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
    # A tool row's full form, shown when the row is expanded (the CLI's Ctrl+O).
    detail: NotRequired[str]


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
    # A tool row's full form, shown when the row is expanded; None for others.
    detail: str | None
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
    # The hooks' manager for this conversation, kept across its messages. The
    # shared task would build a fresh one per message, and a hook that holds
    # state between messages (the memory reviewer's waiting turns) would lose it
    # at each message's end. Adopted from the first message's run; `None` before.
    hook_manager: HookManager | None = field(default=None, repr=False)
    # False when `hook_manager` is the chat task's configured one, which every
    # conversation of the task shares: its release fires `SessionEnd` on it but
    # leaves its other conversations' pending hooks running.
    owns_hook_manager: bool = True
    # `time.monotonic()` of the last finished message, and the finish an `Idle`
    # was already fired for: one `Idle` per quiet spell (`chat_session_quiet`).
    last_turn_finished_at: float | None = None
    idle_offered_for: float | None = None

    def touch(self) -> None:
        self.last_activity = time.monotonic()

    def is_evictable(self) -> bool:
        """Whether nobody is using the session: no run, no reader, no pending approval."""
        if self.is_processing or self.active_streams > 0:
            return False
        channel = self.approval_channel
        return channel is None or not channel.has_pending_approvals()
