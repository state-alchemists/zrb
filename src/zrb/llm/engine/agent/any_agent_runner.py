"""The two calls a host makes on a run loop: build an agent, then run it.

A protocol for the seam a test, or an engine of someone else's, stands in at;
`runner.py` is the implementation zrb ships.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from zrb.llm.engine.agent.any_agent import AnyAgent


class AnyAgentRunner(Protocol):
    def create_agent(self, **kwargs: object) -> AnyAgent: ...

    async def run_agent(self, **kwargs: object) -> tuple[object, list[object]]: ...
