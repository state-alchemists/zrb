"""Background (fire-and-forget) subagent delegation.

``DelegateToAgent(background=True)`` starts a subagent and returns a handle
immediately; ``GetDelegationResult`` polls that handle. One tool, two entry
points — the same shape as ``Shell`` and ``MonitorProcess``.

``asyncio.ensure_future`` copies the parent's ``contextvars``, so the
background agent inherits its UI, yolo, permission policy and approval channel.
The registry is process-scoped; results do not survive a restart.

``background_delegation_live_context`` pushes a completion notice into the
parent's next turn.
"""

from __future__ import annotations

import asyncio
import contextvars
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Annotated

from pydantic import Field

from zrb.config.config import CFG
from zrb.llm.capabilities.permission import Capability, tag
from zrb.llm.capabilities.tool.purpose import Purpose
from zrb.llm.contracts.shared.agent_state import get_current_ui
from zrb.llm.contracts.shared.ambient_state import (
    get_current_tool_session,
    get_session_ownership_key,
)
from zrb.llm.contracts.shared.in_flight_work import register_in_flight_checker
from zrb.llm.contracts.shared.shell_cut import (
    WaitEnding,
    interrupted_notice,
    wait_for_ending,
    wait_notice,
)
from zrb.llm.presentation.ui.buffered.ui import BufferedUI
from zrb.llm.presentation.ui.fallback.resolution import resolve_ui
from zrb.util.cli.ansi import strip_ansi
from zrb.util.string.name import get_random_name

if TYPE_CHECKING:
    from zrb.context.any_context import AnyContext


class _BackgroundRegistry:
    """Process-lifetime registry of background delegation tasks keyed by handle."""

    def __init__(self) -> None:
        self._tasks: dict[str, asyncio.Task] = {}
        self._buffers: dict[str, BufferedUI] = {}
        self._agent_names: dict[str, str] = {}
        # The chat session that started each task. The registry is process-wide,
        # the work in it is not: one session's teardown must not cancel another
        # session's delegation (see `cancel_all`).
        self._owners: dict[str, str] = {}
        self._notified: set[str] = set()

    def start(
        self,
        handle: str,
        agent_name: str,
        coro,
        buffered_ui: BufferedUI,
        owner: str = "",
    ) -> None:
        self.adopt(handle, agent_name, asyncio.ensure_future(coro), buffered_ui, owner)

    def adopt(
        self,
        handle: str,
        agent_name: str,
        task: asyncio.Task,
        buffered_ui: BufferedUI,
        owner: str = "",
    ) -> None:
        """Take over a delegation that is already running, under *handle*.

        The synchronous `DelegateToAgent` hands its sub-agent over this way when
        a send-now moves it aside. The task, its transcript and its agent name
        are recorded exactly as `start` records them, so `GetDelegationResult`
        collects it like any other background delegation. *owner* is the chat
        session the work belongs to.
        """
        self._tasks[handle] = task
        self._buffers[handle] = buffered_ui
        self._agent_names[handle] = agent_name
        self._owners[handle] = owner

    def peek_done(self, handles: set[str]) -> list[tuple[str, str]]:
        """Return (handle, agent_name) for handles newly finished since the last
        call. Does not consume them; only ``poll``/``collect`` do."""
        newly_done = []
        for handle in handles:
            if handle in self._notified:
                continue
            task = self._tasks.get(handle)
            if task is not None and task.done():
                self._notified.add(handle)
                newly_done.append((handle, self._agent_names.get(handle, "?")))
        return newly_done

    async def collect(self, handle: str, wait: float = 0.0) -> str:
        """Poll a handle, blocking up to ``wait`` seconds; timeout leaves the task running.

        An interrupting message ends the wait rather than holding the turn, and
        the call reports itself interrupted: the sub-agent keeps running, and
        the same call collects it again.
        """
        task = self._tasks.get(handle)
        if task is not None and not task.done() and wait > 0:
            capped = min(wait, CFG.LLM_BACKGROUND_WAIT_MAX)
            ui = get_current_ui()
            queued = ui.input.wait_for_queued_message() if ui is not None else None
            ending = await wait_for_ending({task}, capped, queued)
            # The sub-agent can settle as the wait ends, or while the wait's own
            # tasks are reaped: `poll` below consumes a finished handle, so the
            # notice must not send the model back to this one.
            if ending is WaitEnding.CEILING and not task.done():
                # The poll alone leaves the model believing it waited the time
                # it asked for; the notice says what the wait actually held.
                return f"{self.poll(handle)}\n{wait_notice(wait, capped)}"
            if ending is not WaitEnding.EXITED and not task.done():
                return (
                    interrupted_notice(
                        f"GetDelegationResult(handle='{handle}', wait=N)"
                    )
                    + "\n\n"
                    + self.poll(handle)
                )
        return self.poll(handle)

    def _consume(self, handle: str) -> tuple[asyncio.Task | None, BufferedUI | None]:
        """Drop every record of *handle*; return its task and buffer."""
        self._agent_names.pop(handle, None)
        self._owners.pop(handle, None)
        self._notified.discard(handle)
        return self._tasks.pop(handle, None), self._buffers.pop(handle, None)

    async def cancel(self, handle: str) -> str:
        """Cancel an outstanding background agent and consume its handle."""
        task, _ = self._consume(handle)
        if task is None:
            return (
                f"Unknown handle '{handle}'. [SYSTEM SUGGESTION]: it may have "
                "already been collected or killed, or never existed."
            )
        if not task.done():
            task.cancel()
        return f"Killed background agent '{handle}'."

    def poll(self, handle: str) -> str:
        task = self._tasks.get(handle)
        if task is None:
            return (
                f"Unknown handle '{handle}'. [SYSTEM SUGGESTION]: it may have "
                "already been collected, or never existed. Handles are returned "
                "by DelegateToAgent called with background=true."
            )
        if not task.done():
            return (
                f"Background agent '{handle}' is still running. Call "
                "GetDelegationResult again with wait=N to block up to N seconds, "
                "or kill=True to stop it."
            )

        _, buffered = self._consume(handle)
        # The model doesn't render ANSI styling.
        output = (
            strip_ansi(buffered.get_buffered_output()) if buffered is not None else ""
        )
        prefix = f"{output}\n" if output else ""

        try:
            result = task.result()
            body = result.result if result.success else f"Error: {result.error}"
            status = "completed"
        except Exception as e:  # noqa: BLE001
            body = f"failed: {e}"
            status = "failed"

        return f"[{handle}] {status}:\n\n{prefix}{body}"

    def has_live_handle(self, owner: str = "") -> bool:
        """Whether a delegation *owner* started is still running.

        A finished-but-uncollected task is not live: its result is waiting to be
        read, which is a turn's next step rather than work still in flight.
        """
        return any(
            not task.done()
            for handle, task in self._tasks.items()
            if not owner or self._owners.get(handle, "") == owner
        )

    def cancel_all(self, owner: str = "") -> None:
        """Cancel outstanding background tasks: every one, or only *owner*'s.

        Session teardown passes the chat session that is ending, so one
        session's exit cancels only its own delegations; another session's
        handles stay reachable.
        """
        mine = [
            handle
            for handle in self._tasks
            if not owner or self._owners.get(handle, "") == owner
        ]
        for handle in mine:
            task, _ = self._consume(handle)
            if task is not None and not task.done():
                task.cancel()


_registry = _BackgroundRegistry()


def get_background_registry() -> _BackgroundRegistry:
    """Public accessor for the background-delegation registry."""
    return _registry


register_in_flight_checker(
    "delegate_background",
    lambda: get_background_registry().has_live_handle(
        get_session_ownership_key(get_current_tool_session())
    ),
)


# A ContextVar isolates sessions: each chat session runs its own asyncio task.
_own_background_handles: contextvars.ContextVar[set[str] | None] = (
    contextvars.ContextVar("own_background_handles", default=None)
)


def get_own_background_handles() -> set[str]:
    """Handles this session's own background delegations minted so far."""
    return _own_background_handles.get() or set()


def register_background_handle(handle: str) -> None:
    """Record *handle* as one this session started, for the live-context notice."""
    handles = _own_background_handles.get()
    if handles is None:
        handles = set()
        _own_background_handles.set(handles)
    handles.add(handle)


def background_delegation_live_context(ctx: "AnyContext") -> str | None:
    """Live-context provider: surface newly-finished background delegations.

    *ctx* is unused; it matches the ``SimplePrompt`` signature.
    """
    done = _registry.peek_done(get_own_background_handles())
    if not done:
        return None
    return "\n".join(
        f'Background delegation "{handle}" (agent: {agent_name}) has '
        f'completed — call GetDelegationResult(handle="{handle}") to '
        "retrieve it."
        for handle, agent_name in done
    )


def start_background_run(
    label: str,
    create_coro: Callable[[BufferedUI], Awaitable[object]],
) -> str:
    """Start a delegation in the background under a fresh handle and return it.

    *create_coro* receives the run's buffered UI because the UI has to carry the
    handle in its prefix, and the handle does not exist until here. *label* names
    the run in that prefix, in the completion notice, and in the start message.
    """
    handle = get_random_name(separator="-", add_random_digit=True)
    buffered_ui = BufferedUI(
        resolve_ui(get_current_ui()),
        prefix=f"[{label}:{handle}] ",
        session_id=get_session_ownership_key(get_current_tool_session()),
    )

    # The buffer's own session is the owner: teardown cancels only its own.
    _registry.start(
        handle, label, create_coro(buffered_ui), buffered_ui, buffered_ui.session_id
    )
    register_background_handle(handle)
    return (
        f"Started background agent '{label}'. Handle: {handle}. "
        "Call GetDelegationResult with this handle to collect the result."
    )


def create_get_delegation_result_tool():
    async def get_delegation_result(
        handle: Annotated[
            str,
            Field(
                description=(
                    "The handle returned by DelegateToAgent(background=true) "
                    "for the background run to check."
                )
            ),
        ],
        wait: Annotated[
            float,
            Field(
                description=(
                    "Block up to this many seconds (capped by "
                    "LLM_BACKGROUND_WAIT_MAX), returning the instant the agent "
                    "finishes; on timeout, returns a 'still running' status "
                    "instead. 0 (default) returns immediately."
                )
            ),
        ] = 0,
        kill: Annotated[
            bool,
            Field(
                description=(
                    "True cancels the background agent instead of collecting "
                    "its result."
                )
            ),
        ] = False,
        purpose: Purpose = "",
    ) -> str:
        """Return the result of a background delegation, or a 'still running'
        status. Once a completed result is collected, the handle is consumed.

        Call it with the handle a background delegation returned, and poll while
        the status says running; pass `kill=True` to cancel instead.
        """
        if kill:
            return await _registry.cancel(handle)
        return await _registry.collect(handle, wait)

    get_delegation_result.__name__ = "GetDelegationResult"
    tag(get_delegation_result, Capability.META)
    return get_delegation_result
