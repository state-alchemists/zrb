"""The Stop payload a voice turn hands to speech.

A structured reply is not a string with a marker: the body is the turn's
answer, and the ear's line and tone travel beside it. The Stop hook reads the
fields, so these pin that they survive the runner's history rewrite.
"""

from unittest.mock import MagicMock

import pytest
from pydantic_ai import AgentRunResultEvent

from zrb.llm.capabilities.hook.contracts.interface import HookContext, HookResult
from zrb.llm.capabilities.hook.contracts.types import HookEvent
from zrb.llm.capabilities.hook.manager import HookManager
from zrb.llm.contracts.config.limiter import LLMLimiter
from zrb.llm.contracts.util.spoken_reply import SpokenReply
from zrb.llm.engine.agent.run.runner import run_agent


def _run_from(agen_func):
    """An ``agent.run`` mock that feeds *agen_func*'s events to the handler."""

    async def fake_run(*args, **kwargs):
        handler = kwargs.pop("event_stream_handler", None)
        result_holder = []

        async def events():
            async for event in agen_func(*args, **kwargs):
                if isinstance(event, AgentRunResultEvent):
                    result_holder.append(event.result)
                    return
                yield event

        if handler is not None:
            await handler(MagicMock(), events())
        else:
            async for _ in events():
                pass
        return result_holder[0] if result_holder else None

    return fake_run


def _voice_agent(reply: SpokenReply):
    agent = MagicMock()
    result = MagicMock()
    result.output = reply
    result.all_messages.return_value = []

    async def _gen(*args, **kwargs):
        yield AgentRunResultEvent(result=result)

    agent.run = _run_from(_gen)
    return agent


@pytest.mark.asyncio
async def test_a_voice_reply_stop_payload_carries_its_ear_and_tone():
    captured: dict = {}

    async def rec(context: HookContext) -> HookResult:
        if context.event == HookEvent.STOP:
            captured.update(context.event_data)
        return HookResult()

    manager = HookManager(search_dirs=[])
    manager.add_hook(rec, events=[HookEvent.STOP])

    await run_agent(
        agent=_voice_agent(
            SpokenReply(spoken="The parser is fixed.", body="Detail.", emotion="happy")
        ),
        message="hi",
        message_history=[],
        limiter=LLMLimiter(),
        hook_manager=manager,
    )

    assert captured["spoken"] == "The parser is fixed."
    assert captured["emotion"] == "happy"
    assert captured["output"] == "Detail."
