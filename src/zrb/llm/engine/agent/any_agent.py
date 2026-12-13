"""The one call zrb makes on an agent, as a caller sees it.

A protocol for the part of pydantic-ai's `Agent` that a caller uses: run a message
and answer with a result. Building an agent, with its model, tools and prompt, is
`common.py`'s.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from zrb.llm.engine.agent.any_agent_result import AnyAgentResult


class AnyAgent(Protocol):
    async def run(self, message: object, **kwargs: object) -> AnyAgentResult: ...
