"""A turn the model never answered in the expected shape.

A structured answer is a tool call, so a model that answers in prose spends the
output-retry budget and pydantic-ai gives up with
`UnexpectedModelBehavior: Exceeded maximum output retries`. These pin that the
turn keeps what the model actually wrote instead of failing, and that nothing
of it is read aloud.
"""

from unittest.mock import MagicMock

import pytest
from pydantic_ai import PartStartEvent
from pydantic_ai.exceptions import UnexpectedModelBehavior
from pydantic_ai.messages import (
    ModelRequest,
    ModelResponse,
    TextPart,
    UserPromptPart,
)

from zrb.llm.capabilities.hook.contracts.interface import HookContext, HookResult
from zrb.llm.capabilities.hook.contracts.types import HookEvent
from zrb.llm.capabilities.hook.manager import HookManager
from zrb.llm.contracts.config.limiter import LLMLimiter
from zrb.llm.engine.agent.run.output_salvage import last_written_text
from zrb.llm.engine.agent.run.runner import run_agent

PROSE = "Now final_result. The emoji rule is gone, so this is the reply."


class _ExhaustedOutput(UnexpectedModelBehavior):
    pass


def _exhausted() -> Exception:
    return _ExhaustedOutput("Exceeded maximum output retries (1)")


def _agent_that_wrote(then_raise: Exception):
    """An agent whose run streams *PROSE*, then fails on the reply's shape."""
    agent = MagicMock()

    async def fake_run(*args, **kwargs):
        handler = kwargs.pop("event_stream_handler", None)
        history = [
            ModelRequest(parts=[UserPromptPart(content="hi")]),
            ModelResponse(parts=[TextPart(content=PROSE)]),
        ]
        context = MagicMock()
        context.messages = history

        async def events():
            yield PartStartEvent(index=0, part=TextPart(content=PROSE))

        if handler is not None:
            await handler(context, events())
        raise then_raise

    agent.run = fake_run
    return agent


@pytest.mark.asyncio
async def test_a_prose_reply_is_kept_when_the_shape_retries_run_out():
    result, _ = await run_agent(
        agent=_agent_that_wrote(_exhausted()),
        message="hi",
        message_history=[],
        limiter=LLMLimiter(),
    )

    assert result == PROSE


@pytest.mark.asyncio
async def test_a_kept_prose_reply_is_shown_and_never_said():
    """What the model wrote while failing to answer is planning, so it is kept
    for the screen and left out of the ear."""
    captured: dict = {}

    async def record(context: HookContext) -> HookResult:
        data = context.event_data
        if context.event == HookEvent.STOP and isinstance(data, dict):
            captured.update(data)
        return HookResult()

    manager = HookManager(search_dirs=[])
    manager.add_hook(record, events=[HookEvent.STOP])

    await run_agent(
        agent=_agent_that_wrote(_exhausted()),
        message="hi",
        message_history=[],
        limiter=LLMLimiter(),
        hook_manager=manager,
    )

    assert captured["output"] == PROSE
    assert captured["spoken"] == ""
    assert captured["emotion"] == ""


@pytest.mark.asyncio
async def test_an_unrelated_failure_is_still_a_failure():
    with pytest.raises(RuntimeError):
        await run_agent(
            agent=_agent_that_wrote(RuntimeError("provider exploded")),
            message="hi",
            message_history=[],
            limiter=LLMLimiter(),
        )


def test_only_the_final_response_counts_as_the_answer():
    """Text from an earlier response was progress before a tool call, not the
    answer, so it is not promoted into one."""
    history = [
        ModelRequest(parts=[UserPromptPart(content="hi")]),
        ModelResponse(parts=[TextPart(content="Let me read that file.")]),
        ModelRequest(parts=[]),
        ModelResponse(parts=[TextPart(content="Here is the answer.")]),
    ]

    assert last_written_text(history) == "Here is the answer."


def test_no_written_text_means_nothing_to_keep():
    history = [
        ModelRequest(parts=[UserPromptPart(content="hi")]),
        ModelResponse(parts=[TextPart(content="   ")]),
    ]

    assert last_written_text(history) == ""
    assert last_written_text(None) == ""
