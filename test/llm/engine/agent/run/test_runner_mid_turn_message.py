"""Integration test: a message typed while a tool waits is read in that turn.

The wait a tool runs (`MonitorProcess`, `GetDelegationResult`) stops when the
user writes, and its result says their message comes right after it. These
tests hold that promise end to end: the real `BaseUI` queue and delivery
ladder, `run_agent` and a real pydantic-ai `Agent`, with only the model
scripted. A unit test on either side passed while the message landed one
request late.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from pydantic_ai import Agent
from pydantic_ai.messages import ModelRequest, UserPromptPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel

from zrb.context.context import Context
from zrb.context.shared_context import SharedContext
from zrb.llm.capabilities.hook.builtin.finish_nudge_request import (
    count_typed_messages,
)
from zrb.llm.capabilities.hook.contracts.interface import HookContext, HookResult
from zrb.llm.capabilities.hook.contracts.types import HookEvent
from zrb.llm.capabilities.hook.manager import HookManager
from zrb.llm.contracts.config.limiter import LLMLimiter
from zrb.llm.engine.agent.run.runner import run_agent
from zrb.llm.presentation.ui.base.ui import BaseUI

_TYPED = "also check the docs"


class _QuietUI(BaseUI):
    """A `BaseUI` with its front-end methods answered and its output dropped."""

    def append_to_output(self, *values, sep=" ", end="\n", kind="text", **kwargs):
        pass

    async def ask_user(self, prompt: str) -> str:
        return "yes"

    async def run_interactive_command(self, cmd, shell=False):
        return 0

    async def run_async(self) -> str:
        return ""


def _create_ui() -> _QuietUI:
    return _QuietUI(
        ctx=Context(SharedContext(), "test", 0, ""),
        llm_task=MagicMock(hook_manager=None, active_hook_manager=None),
        history_manager=MagicMock(),
    )


def _prompts(request: ModelRequest) -> list[str]:
    return [
        part.content
        for part in request.parts
        if isinstance(part, UserPromptPart) and isinstance(part.content, str)
    ]


def _create_waiting_agent(ui: _QuietUI, requests: list[list[str]]) -> Agent:
    """An agent whose model calls `Wait` once, then answers.

    `Wait` stands in for a tool blocked on background work: the user types
    while it waits, the wait stops for them, and the tool returns the notice.
    The message is aged past the queue's grace so the wait ends at once, as it
    would after the grace ran out.
    """

    async def stream_fn(messages, info: AgentInfo):
        requests.append(
            [
                text
                for m in messages
                if isinstance(m, ModelRequest)
                for text in _prompts(m)
            ]
        )
        if len(requests) == 1:
            yield {0: DeltaToolCall(name="Wait", json_args="{}", tool_call_id="w1")}
            return
        yield "answered"

    agent = Agent(FunctionModel(stream_function=stream_fn))

    @agent.tool_plain
    async def Wait() -> str:
        ui.submit_message(_TYPED)
        for entry in ui.message_queue.pending():
            entry.queued_at -= 10
        await ui.wait_for_queued_message()
        return "[interrupted] The user sent a message. It comes right after this."

    return agent


@pytest.mark.asyncio
async def test_a_message_typed_during_a_wait_reaches_the_next_request():
    ui = _create_ui()
    requests: list[list[str]] = []

    result, history = await run_agent(
        agent=_create_waiting_agent(ui, requests),
        message="watch the build",
        message_history=[],
        limiter=LLMLimiter(),
        ui=ui,
        yolo=True,
    )

    assert result == "answered"
    assert _TYPED not in requests[0]
    assert _TYPED in requests[1]
    assert ui.queued_message_count == 0
    assert ui.active_run_context is None
    assert (
        sum(_TYPED in _prompts(m) for m in history if isinstance(m, ModelRequest)) == 1
    )


@pytest.mark.asyncio
async def test_the_stop_hook_counts_the_typed_message_as_the_users():
    """The finish nudge reopens its budget for a message the user typed into
    the turn; that needs the channel stamp to survive into the Stop payload."""
    ui = _create_ui()
    seen: list[int] = []

    async def record(context: HookContext) -> HookResult:
        seen.append(count_typed_messages(context.event_data.get("turn")))
        return HookResult()

    manager = HookManager(search_dirs=[])
    manager.add_hook(record, events=[HookEvent.STOP])

    await run_agent(
        agent=_create_waiting_agent(ui, []),
        message="watch the build",
        message_history=[],
        limiter=LLMLimiter(),
        ui=ui,
        yolo=True,
        hook_manager=manager,
    )

    assert seen == [1]
