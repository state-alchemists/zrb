"""The three shapes a piece of tool-call middleware takes.

An argument formatter renders a call, a response handler answers a user's reply, and a
policy decides before the prompt is shown; each receives the next one in its chain as an
argument, so the chain settles who answers. Running the chains is `handler`'s job.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Awaitable, Callable

if TYPE_CHECKING:
    from zrb.llm.contracts.ui.any_agent_output import AnyAgentOutput
    from zrb.llm.engine.agent.types import ToolCallPart


ResponseHandler = Callable[
    [
        "AnyAgentOutput",
        "ToolCallPart",
        str,
        Callable[["AnyAgentOutput", "ToolCallPart", str], Awaitable[Any]],
    ],
    Awaitable[Any],
]

ToolPolicy = Callable[
    [
        "AnyAgentOutput",
        "ToolCallPart",
        Callable[["AnyAgentOutput", "ToolCallPart"], Awaitable[Any]],
    ],
    Awaitable[Any],
]

ArgumentFormatter = Callable[
    ["AnyAgentOutput", "ToolCallPart", str], Awaitable[str | None]
]
