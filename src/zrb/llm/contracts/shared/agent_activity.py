"""Process-global, per-session registry of running sub-agents."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable


@runtime_checkable
class HasActivityTracking(Protocol):
    """A UI that knows which sub-agent it is, and can report that run's activity.

    Structural on purpose: two callers ask this question of a UI they received
    as `AnyUI` and must not name the class that answers it — `BufferedUI` sits
    in the presentation layer, four layers above them. `tool/delegate/runner.py`
    asks it to decide whether to track a run; `subagent/parent_message.py` asks
    it to learn whether the current UI is a sub-agent that has a parent to
    message. A backend that answers all five members is one, whatever it is
    called.
    """

    def set_activity_id(self, agent_id: str) -> None: ...
    @property
    def agent_id(self) -> str | None:
        """The delegated agent's id, or None until `set_activity_id` is called."""
        ...

    @property
    def session_id(self) -> str:
        """The chat session this sub-agent belongs to."""
        ...

    def set_label(self, prefix: str) -> None: ...
    @property
    def label(self) -> str: ...


@dataclass
class AgentActivity:
    agent_id: str
    name: str
    ordinal: int = 0  # display number; the panel is the legend for output prefixes
    task: str = ""  # the deliverable/task the agent was assigned
    last_line: str = ""


class AgentActivityRegistry:
    """Tracks currently-running sub-agents for the activity panel, per session.

    Entries are dropped on finish: the panel shows only what is running now and
    self-clears, while each agent's full result is already flushed to the output.
    """

    def __init__(self) -> None:
        self._agents: dict[str, dict[str, AgentActivity]] = {}
        self._counters: dict[str, int] = {}

    def start(
        self, agent_id: str, name: str, task: str = "", session_id: str = ""
    ) -> int:
        """Track a sub-agent and return its display ordinal (#1, #2, ...)."""
        counter = self._counters.get(session_id, 0) + 1
        self._counters[session_id] = counter
        self._agents.setdefault(session_id, {})[agent_id] = AgentActivity(
            agent_id=agent_id, name=name, ordinal=counter, task=task.strip()
        )
        return counter

    def update(self, agent_id: str, text: str, session_id: str = "") -> None:
        agent = self._agents.get(session_id, {}).get(agent_id)
        if agent is None:
            return
        for line in reversed(text.splitlines()):
            if line.strip():
                agent.last_line = line.strip()
                return

    def finish(self, agent_id: str, session_id: str = "") -> None:
        bucket = self._agents.get(session_id)
        if bucket is None:
            return
        bucket.pop(agent_id, None)
        # Drop the session's bucket and counter once its batch fully drains, so
        # finished sessions do not accumulate and the next fan-out starts at #1.
        if not bucket:
            self._agents.pop(session_id, None)
            self._counters.pop(session_id, None)

    def active(self, session_id: str = "") -> list[AgentActivity]:
        return list(self._agents.get(session_id, {}).values())

    def snapshot(self, session_id: str = "") -> list[dict[str, object]]:
        """Serializable view for non-TUI backends (web/polling poll responses)."""
        return [
            {
                "agent_id": a.agent_id,
                "name": a.name,
                "ordinal": a.ordinal,
                "task": a.task,
                "last_line": a.last_line,
            }
            for a in self._agents.get(session_id, {}).values()
        ]

    def clear(self, session_id: str | None = None) -> None:
        """Clear one session's entries, or every session's when *session_id*
        is omitted (e.g. process-lifetime teardown)."""
        if session_id is None:
            self._agents.clear()
            self._counters.clear()
        else:
            self._agents.pop(session_id, None)
            self._counters.pop(session_id, None)

    def tracked_session_count(self) -> int:
        """Return the number of tracked session buckets."""
        return len(self._agents)


agent_activity_registry = AgentActivityRegistry()
