"""In-memory registry for live delegated sub-agent sessions.

Messages are injected into an active run when possible; otherwise they queue
for a continuation using the session's accumulated history."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, cast

from zrb.config.config import CFG
from zrb.llm.capabilities.history_manager.conversation_naming import (
    ConversationNamingError,
    suggest_slug,
)
from zrb.llm.contracts.config.limiter import get_run_llm_limiter
from zrb.llm.contracts.shared.agent_activity import agent_activity_registry
from zrb.llm.contracts.shared.delegation_api import (
    register_live_session_registry,
    register_start_titling,
)
from zrb.llm.contracts.shared.live_delivery import steer_into_live_run
from zrb.llm.contracts.shared.subagent_turn import SubAgentTurn, run_subagent_turn
from zrb.llm.contracts.ui.any_ui_message_sink import AnyUIMessageSink
from zrb.llm.engine.agent.run.authority_snapshot import capture_current_authority

if TYPE_CHECKING:
    from zrb.llm.contracts.shared.delegation_api import LiveSessionRegistryAPI
    from zrb.llm.engine.agent.run.authority_snapshot import AuthoritySnapshot
    from zrb.llm.orchestration.subagent.manager.manager import SubAgentManager
    from zrb.llm.presentation.ui.buffered import BufferedUI


@dataclass
class LiveSubAgentSession:
    """One delegated sub-agent's live, in-memory conversation state."""

    agent_id: str
    agent_name: str
    session_id: str
    sub_agent_manager: "SubAgentManager"
    buffered_ui: "BufferedUI"
    # The original delegation's run_scope. Continuations reuse it so
    # file_observation.py remembers what earlier turns already read.
    run_scope: str = field(default_factory=lambda: uuid.uuid4().hex)
    # What the original delegation was granted (permission policy, yolo,
    # sandbox), captured while its scope was bound; continuations rebind it
    # rather than inherit later ambient state (see `authority_snapshot.py`).
    authority: "AuthoritySnapshot | None" = None
    history: list = field(default_factory=list)
    pending_queue: list[str] = field(default_factory=list)
    state: str = "idle"  # "idle" | "running"
    # The task driving this session's run (a `send_message` continuation or
    # the original delegate turn); `cancel` stops it.
    active_task: "asyncio.Task | None" = None
    # True only between `cancel` and the task handling its CancelledError, so
    # `run_agent_task` swallows a human cancel but not the main run's own.
    cancelled_by_human: bool = False
    # Sticky "a human cancelled this session": the main agent only heard
    # "Cancelled by user", so a continuation hands it the latest response on
    # its natural end (`_report_latest_response_to_parent`).
    notify_parent_on_end: bool = False
    # Agent-originated messages in either direction, bounded by
    # `CFG.LLM_AGENT_MESSAGE_LIMIT` so two agents cannot answer each other forever.
    agent_messages_sent: int = 0
    # A short topic from the small model (ADR-0097); empty until named, and
    # for a session restored from disk.
    title: str = ""
    # Saves the history after each continuation under the session's transcript
    # name (best-effort); set when the transcript is first saved or restored.
    persist_history: "Callable[[list], None] | None" = None

    def set_active_task(self, task: "asyncio.Task | None") -> None:
        """Set the task driving this session's run, if any."""
        self.active_task = task

    def is_turn_owner(self) -> bool:
        """Whether the task calling this is the session's current owner."""
        task = _current_task()
        return task is not None and self.active_task is task

    def consume_cancelled_flag(self) -> bool:
        """Read-and-reset the human-cancel flag (see `cancelled_by_human`)."""
        flag = self.cancelled_by_human
        self.cancelled_by_human = False
        return flag


class LiveSubAgentSessionRegistry:
    """Tracks live sub-agent sessions per chat session_id, mirroring
    `agent_activity_registry`'s session-scoping so multi-session use (the web
    runner) never bleeds one session's sub-agents into another's."""

    def __init__(self) -> None:
        self._sessions: dict[str, dict[str, LiveSubAgentSession]] = {}

    def add_session(
        self,
        session_id: str,
        agent_id: str,
        agent_name: str,
        sub_agent_manager: "SubAgentManager",
        buffered_ui: "BufferedUI",
        yolo_override: bool | None = None,
    ) -> LiveSubAgentSession:
        """Register a live session, capturing the caller's current authority.

        Called synchronously from `run_agent_task` while the delegating
        turn's own scope is still bound, so `capture_current_authority` sees
        the real grant — not whatever is ambient whenever a later
        continuation happens to run (see `authority_snapshot.py`).
        `yolo_override` is the same per-call override `run_agent_task` passes
        to its own `run_agent()` call for the original turn.

        The entry starts out "running": the original delegation owns this
        session's turn from the moment it registers. A human message that
        arrives before `active_task` is set, or between the turn's rounds when
        there is no `active_run_context` to steer into, must queue behind that
        turn rather than spawn a concurrent continuation.
        """
        entry = LiveSubAgentSession(
            agent_id=agent_id,
            agent_name=agent_name,
            session_id=session_id,
            sub_agent_manager=sub_agent_manager,
            buffered_ui=buffered_ui,
            authority=capture_current_authority(yolo_override),
            state="running",
        )
        self._sessions.setdefault(session_id, {})[agent_id] = entry
        return entry

    def get(self, session_id: str, agent_id: str) -> "LiveSubAgentSession | None":
        return self._sessions.get(session_id, {}).get(agent_id)

    def active(self, session_id: str) -> list[LiveSubAgentSession]:
        """Every tracked session for *session_id* — running and finished
        alike, ordered by registration. The picker's data source: a finished
        sub-agent stays selectable for the rest of the chat session."""
        return list(self._sessions.get(session_id, {}).values())

    def mark_turn_finished(
        self,
        session_id: str,
        agent_id: str,
        history: list,
        drain_pending: bool = True,
    ) -> None:
        """Record the just-finished turn's resulting history and go idle.

        *drain_pending* starts a continuation for messages queued during the
        turn. A successful turn passes True; a turn that failed or whose
        parent was cancelled passes False and drops the queue instead: a
        continuation started from an abnormally ended run is detached from
        the run that would have reported it.
        """
        entry = self.get(session_id, agent_id)
        if entry is None:
            return
        entry.history = history
        entry.state = "idle"
        if entry.is_turn_owner():
            entry.active_task = None
        if not drain_pending:
            entry.pending_queue.clear()
            return
        if entry.pending_queue and _current_task() is not None:
            # Messages arrived while the finished turn was between rounds,
            # where there was no live run to steer them into: that turn is
            # over, so deliver them as one continuation instead of leaving
            # them queued until the next message happens to start one.
            self._start_continuation(entry)

    async def send_message(self, session_id: str, agent_id: str, text: str) -> bool:
        """Deliver *text* to the sub-agent *agent_id*: inject it live if its
        turn is currently in flight, otherwise queue it (starting a
        continuation immediately if the session is idle).

        Returns False only when no such session is registered — the caller
        (a human navigating the TUI) should never see this for an entry the
        picker itself listed.
        """
        entry = self.get(session_id, agent_id)
        if entry is None:
            return False
        run_context = getattr(entry.buffered_ui, "active_run_context", None)
        if steer_into_live_run(run_context, text, []):
            return True
        entry.pending_queue.append(text)
        if entry.state == "idle":
            self._start_continuation(entry)
        return True

    def restore_session(
        self,
        session_id: str,
        agent_id: str,
        agent_name: str,
        sub_agent_manager: "SubAgentManager",
        buffered_ui: "BufferedUI",
        history: list,
    ) -> LiveSubAgentSession:
        """Register an idle session rebuilt from a saved transcript. It has no
        authority snapshot: a continuation runs under the permissions in force
        when it starts, not ones granted in an earlier process (ADR-0097)."""
        entry = LiveSubAgentSession(
            agent_id=agent_id,
            agent_name=agent_name,
            session_id=session_id,
            sub_agent_manager=sub_agent_manager,
            buffered_ui=buffered_ui,
            history=history,
        )
        self._sessions.setdefault(session_id, {})[agent_id] = entry
        return entry

    def has_message_budget(self, session_id: str, agent_id: str) -> bool:
        """Whether *agent_id*'s session may send another agent-originated
        message (`LLM_AGENT_MESSAGE_LIMIT`)."""
        entry = self.get(session_id, agent_id)
        return entry is not None and entry.agent_messages_sent < (
            CFG.LLM_AGENT_MESSAGE_LIMIT
        )

    def record_agent_message(self, session_id: str, agent_id: str) -> None:
        """Count one agent-originated message sent for *agent_id*'s session."""
        entry = self.get(session_id, agent_id)
        if entry is not None:
            entry.agent_messages_sent += 1

    def describe_send_refusal(self, session_id: str, agent_id: str) -> str:
        """Why a message to or from *agent_id* was refused, for the model."""
        if self.get(session_id, agent_id) is None:
            live = [e.agent_id for e in self.active(session_id)]
            return (
                f"[SYSTEM SUGGESTION] No sub-agent '{agent_id}'. "
                f"Live sub-agent ids: {', '.join(live) or 'none'}."
            )
        return (
            f"[SYSTEM SUGGESTION] Message limit ({CFG.LLM_AGENT_MESSAGE_LIMIT}) "
            "reached for this delegation; finish the work or wait for the result."
        )

    def get_parent_ui(self, session_id: str, agent_id: str) -> AnyUIMessageSink | None:
        """The parent UI that can take a message from *agent_id*, if any.

        Only a UI that declares an input side has somewhere to put a message; a
        parent that does not is reported as absent, so the sender answers with
        the documented refusal instead of failing on a missing attribute. The
        check is structural — the question is what the parent can do, not which
        class built it — and keeping it that way is what lets the sub-agent
        package name the capability instead of the UI above it.
        """
        entry = self.get(session_id, agent_id)
        parent = entry.buffered_ui.parent_ui if entry else None
        return parent if isinstance(parent, AnyUIMessageSink) else None

    def cancel(self, session_id: str, agent_id: str) -> bool:
        """Cancel what the sub-agent is doing: drop its queued messages and
        cancel its current run task (continuation or original delegation).

        Returns False when no such session is tracked, or when it had nothing
        in flight to cancel — the caller decides whether to report it.

        The run task's own code (``run_agent_task``) swallows the resulting
        CancelledError and returns a "cancelled" result, so cancelling one
        sub-agent of a fan-out does not take down the main agent's turn that
        is awaiting the delegation.
        """
        entry = self.get(session_id, agent_id)
        if entry is None:
            return False
        had_work = bool(entry.pending_queue)
        entry.pending_queue.clear()
        task = entry.active_task
        entry.active_task = None
        if task is not None and not task.done():
            entry.cancelled_by_human = True
            task.cancel()
            had_work = True
        entry.state = "idle"
        if had_work:
            # The main agent only heard "Cancelled by user" from this
            # delegation. If the session is continued, its final reply must be
            # pushed back so the main agent learns what it produced.
            entry.notify_parent_on_end = True
        return had_work

    def clear(self, session_id: str | None = None) -> None:
        """Clear one session's entries, or every session's when *session_id*
        is omitted (e.g. process-lifetime teardown)."""
        if session_id is None:
            for bucket in self._sessions.values():
                for entry in bucket.values():
                    self._cancel_entry_for_clear(entry)
            self._sessions.clear()
        else:
            bucket = self._sessions.get(session_id)
            if bucket is not None:
                for entry in bucket.values():
                    self._cancel_entry_for_clear(entry)
                self._sessions.pop(session_id, None)

    def tracked_session_count(self) -> int:
        """How many distinct session_ids this registry currently holds a
        bucket for. Mirrors `AgentActivityRegistry.tracked_session_count` —
        the same "did teardown actually release it" check a test needs,
        since `active()` alone cannot distinguish "no bucket" from "an empty
        bucket"."""
        return len(self._sessions)

    def _cancel_entry_for_clear(self, entry: LiveSubAgentSession) -> None:
        entry.pending_queue.clear()
        task = entry.active_task
        entry.active_task = None
        if task is not None and not task.done():
            task.cancel()
        entry.state = "idle"

    def _start_continuation(self, entry: LiveSubAgentSession) -> None:
        """Claim *entry* for a continuation and spawn it.

        Called synchronously, before the task is scheduled, so two messages
        arriving back to back cannot both see an idle session and double-spawn.
        """
        entry.state = "running"
        entry.cancelled_by_human = False  # a fresh run, not a stale flag
        entry.active_task = asyncio.ensure_future(_continue_live_session(entry))


live_subagent_session_registry = LiveSubAgentSessionRegistry()

_titling_tasks: set[asyncio.Task] = set()


def start_titling(entry: LiveSubAgentSession, text: str) -> None:
    """Give *entry* a short topic title from *text* in the background (ADR-0097).
    Silent when auto-naming is off or the model fails."""
    if not CFG.LLM_AUTO_NAME_ENABLED or not text.strip():
        return

    async def _title() -> None:
        try:
            title = await suggest_slug(text)
        except ConversationNamingError as e:
            CFG.LOGGER.debug(f"Sub-agent '{entry.agent_name}' left untitled: {e}")
            return
        # The session may have been cleared while the model was answering.
        if (
            live_subagent_session_registry.get(entry.session_id, entry.agent_id)
            is not entry
        ):
            return
        entry.title = title
        # An open picker would otherwise keep showing the untitled row.
        entry.buffered_ui.parent_ui.display.invalidate_ui()

    try:
        task = asyncio.get_running_loop().create_task(_title())
    except RuntimeError:
        return  # no loop to run it on
    _titling_tasks.add(task)
    task.add_done_callback(_titling_tasks.discard)


def _current_task() -> "asyncio.Task | None":
    """The task running this code, or None when there is no running loop."""
    try:
        return asyncio.current_task()
    except RuntimeError:  # e.g. a synchronous caller of `mark_turn_finished`
        return None


async def _continue_live_session(entry: LiveSubAgentSession) -> None:
    """Drain `entry.pending_queue` by running a fresh turn per message,
    continuing the same sub-agent persona's conversation from its
    accumulated history.

    Callers must claim the session with `_start_continuation` before spawning
    this — that synchronous claim is what prevents a second concurrent
    continuation for the same entry, so this function itself holds no lock.
    """
    try:
        while entry.pending_queue:
            text = entry.pending_queue.pop(0)
            try:
                agent = entry.sub_agent_manager.create_agent(entry.agent_name)
            except Exception as e:  # noqa: BLE001
                # A factory-only definition reports a failed factory instead of
                # falling back to an empty agent; nothing sane to continue
                # with, so drop this message like a missing definition.
                CFG.LOGGER.debug(
                    f"Cannot continue live session for '{entry.agent_name}': {e}"
                )
                continue
            if agent is None:
                # The definition disappeared mid-session (reload, removal) --
                # nothing sane to continue with. Drop this message and keep
                # draining the rest rather than looping forever on it.
                CFG.LOGGER.debug(
                    f"Cannot continue live session for '{entry.agent_name}': "
                    "its definition no longer resolves."
                )
                continue
            # Reflected in the compact main-view activity line while this
            # continuation runs, same as the sub-agent's original turn was.
            agent_activity_registry.start(
                entry.agent_id, entry.agent_name, task=text, session_id=entry.session_id
            )
            try:
                # The human watches the reply stream via `entry.buffered_ui`, and
                # no run is bound here: this turn resumes under the authority the
                # delegation was granted, which the turn rebinds around the call.
                _result, history = await run_subagent_turn(
                    SubAgentTurn(
                        agent=agent,
                        message=text,
                        ui=entry.buffered_ui,
                        name=entry.agent_name,
                        run_scope=entry.run_scope,
                        limiter=get_run_llm_limiter(),
                        history=entry.history,
                        authority=entry.authority,
                        nested=True,
                    )
                )
                entry.history = history
                if entry.persist_history is not None:
                    entry.persist_history(history)
            except Exception as e:  # noqa: BLE001
                CFG.LOGGER.debug(
                    f"Live sub-agent continuation for '{entry.agent_name}' failed: {e}"
                )
            finally:
                agent_activity_registry.finish(
                    entry.agent_id, session_id=entry.session_id
                )
    finally:
        # Only the task that still owns the session may finish it. `cancel`
        # hands ownership to no one, and `send_message` can start a
        # replacement turn before the cancelled one handles its
        # CancelledError: that cancelled turn must not idle the replacement,
        # mark <Done> in its view, or report its stale reply to the main agent.
        if entry.is_turn_owner():
            entry.active_task = None
            # Always back to idle, even on CancelledError (not an
            # `Exception`), or a later message would queue forever behind
            # "running".
            entry.state = "idle"
            # Mark the end in the live view, unless a human cancelled it (the
            # TUI already wrote "<Esc> Canceled"). A cancelled-then-continued
            # session also reports its latest response to the main agent.
            if not entry.cancelled_by_human:
                entry.buffered_ui.append_to_output("<Done>")
                if entry.notify_parent_on_end:
                    _report_latest_response_to_parent(entry)


def _report_latest_response_to_parent(entry: LiveSubAgentSession) -> None:
    """Hand a cancelled-then-continued sub-agent's latest response to the main agent.

    The main agent last heard "Cancelled by user" from this delegation; the
    continuation's output streamed only into the sub-agent's own live
    view. On the session's natural end, submit just the continuation's latest
    response (extracted from the accumulated history) through the parent UI,
    which steers it into the live main turn or queues it as the next one.
    Best-effort: a missing parent UI, an empty history, or a delivery failure
    must not break the drain.
    """
    parent = entry.buffered_ui.parent_ui
    # lazy: zrb.llm.contracts.util.history_formatter transitively loads pydantic_ai.
    from zrb.llm.contracts.util.history_formatter import extract_last_response_text

    latest_response = extract_last_response_text(entry.history)
    if not latest_response:
        return
    try:
        # `None`: these are the subagent's words, not the user's, and naming the
        # channel "keyboard" would be a lie the model acts on.
        parent.input.submit_message(latest_response, None)
    except Exception as e:  # noqa: BLE001
        CFG.LOGGER.debug(
            f"Failed to report '{entry.agent_name}' continuation to main agent: {e}"
        )


register_live_session_registry(
    cast("LiveSessionRegistryAPI", live_subagent_session_registry)
)
register_start_titling(start_titling)
