"""The report a finished fan-out child hands back to the batch."""

from __future__ import annotations

import asyncio

from zrb.llm.capabilities.tool.delegate.runner import AgentTaskResult


def format_child_report(agent_name: str, run: asyncio.Task) -> str:
    """Format one finished delegation's report without letting one error fail siblings."""
    if run.cancelled():
        return f"[{agent_name}] Error: cancelled"
    error = run.exception()
    if error is not None:
        return f"[{agent_name}] Error: {error}"
    result: AgentTaskResult = run.result()
    if not result.success:
        return f"{result.agent_name} Error: {result.error}"
    indented_result = "\n".join(
        ["  " + line for line in (result.result or "").splitlines()]
    )
    return f"{result.agent_name} completed:\n{indented_result}"
