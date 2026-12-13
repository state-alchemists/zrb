"""What a host may ask of the registry of live delegated sessions.

A session is addressed by the pair the registry keys on — its parent's session and
the agent's id — and each call either hands one back or says why it cannot be
messaged. The registry that answers is `live_session.py`.
"""

from __future__ import annotations

from typing import Protocol

from zrb.llm.orchestration.subagent.any_live_sub_agent_session import (
    AnyLiveSubAgentSession,
)
from zrb.llm.orchestration.subagent.any_sub_agent_manager import AnySubAgentManager


class AnyLiveSessionRegistry(Protocol):
    def add_session(
        self,
        session_id: str,
        agent_id: str,
        agent_name: str,
        sub_agent_manager: AnySubAgentManager,
        buffered_ui: object,
        yolo_override: bool | None = None,
    ) -> AnyLiveSubAgentSession: ...

    def mark_turn_finished(
        self,
        session_id: str,
        agent_id: str,
        history: list[object],
        drain_pending: bool = True,
    ) -> None: ...

    def has_message_budget(self, session_id: str, agent_id: str) -> bool: ...

    def describe_send_refusal(self, session_id: str, agent_id: str) -> str: ...

    def record_agent_message(self, session_id: str, agent_id: str) -> None: ...

    async def send_message(
        self, session_id: str, agent_id: str, text: str
    ) -> object: ...
