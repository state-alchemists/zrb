"""The Stop payload a voice turn hands to speech.

A structured reply is not a string with a marker: the body is the turn's
answer, and the ear's line and tone travel beside it. The Stop hook reads the
fields, so these pin that they survive the runner's history rewrite.
"""

from unittest.mock import MagicMock

import pytest
from pydantic_ai import AgentRunResultEvent
from pydantic_ai.messages import (
    ModelRequest,
    ModelResponse,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)

from zrb.llm.capabilities.hook.contracts.interface import HookContext, HookResult
from zrb.llm.capabilities.hook.contracts.types import HookEvent
from zrb.llm.capabilities.hook.manager import HookManager
from zrb.llm.contracts.config.limiter import LLMLimiter
from zrb.llm.contracts.util.spoken_reply import OUTPUT_TOOL_NAME, SpokenReply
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


def _voice_agent(reply: SpokenReply, history: list | None = None):
    agent = MagicMock()
    result = MagicMock()
    result.output = reply
    result.all_messages.return_value = [] if history is None else history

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
    assert captured["output"] == (
        'final_result({"spoken": "The parser is fixed.", "body": "Detail.", '
        '"emotion": "happy"})'
    )


def _text_agent(text: str):
    agent = MagicMock()
    result = MagicMock()
    result.output = text
    result.all_messages.return_value = []

    async def _gen(*args, **kwargs):
        yield AgentRunResultEvent(result=result)

    agent.run = _run_from(_gen)
    return agent


@pytest.mark.asyncio
async def test_a_voice_turn_that_answers_in_prose_is_read_from_its_opening():
    """Text is a legal output beside the shape, so a prose reply is the answer.

    It names no line for the ear, so the turn reads its opening — the fallback a
    reply without a block has always had — and the screen keeps the text once.
    """
    captured: dict = {}

    async def rec(context: HookContext) -> HookResult:
        if context.event == HookEvent.STOP:
            captured.update(context.event_data)
        return HookResult()

    manager = HookManager(search_dirs=[])
    manager.add_hook(rec, events=[HookEvent.STOP])

    agent = _text_agent("Main is clean and green.\n\nNothing to do.")
    agent.output_type = SpokenReply | str
    await run_agent(
        agent=agent,
        message="hi",
        message_history=[],
        limiter=LLMLimiter(),
        hook_manager=manager,
    )

    assert captured["spoken"] == "Main is clean and green."
    assert captured["emotion"] == ""
    assert captured["output"] == "Main is clean and green.\n\nNothing to do."


@pytest.mark.asyncio
async def test_a_blank_prose_reply_is_retried_not_failed_inside_the_round():
    """A whitespace-only text is what an overloaded provider returns, and the
    loop already has a recovery for it: the empty-completion retry, which
    regenerates the turn a bounded number of times and then fails it naming the
    provider. Raising inside the round would reach the stream-error path
    instead, which regenerates nothing."""
    manager = HookManager(search_dirs=[])

    agent = _text_agent("   ")
    agent.output_type = SpokenReply | str
    with pytest.raises(RuntimeError, match="empty response"):
        await run_agent(
            agent=agent,
            message="hi",
            message_history=[],
            limiter=LLMLimiter(),
            hook_manager=manager,
        )


@pytest.mark.asyncio
async def test_a_prose_reply_with_no_prose_paragraph_leaves_the_voice_to_the_hook():
    """A reply that is all table or code names no opening. The voice fields stay
    unset rather than carrying an empty line, so the hook reads the reply the way
    it read every reply before the shape — silence is not a fallback."""
    captured: dict = {}

    async def rec(context: HookContext) -> HookResult:
        if context.event == HookEvent.STOP:
            captured.update(context.event_data)
        return HookResult()

    manager = HookManager(search_dirs=[])
    manager.add_hook(rec, events=[HookEvent.STOP])

    agent = _text_agent("| file | change |\n| --- | --- |")
    agent.output_type = SpokenReply | str
    await run_agent(
        agent=agent,
        message="hi",
        message_history=[],
        limiter=LLMLimiter(),
        hook_manager=manager,
    )

    assert captured["spoken"] is None
    assert captured["output"] == "| file | change |\n| --- | --- |"


@pytest.mark.asyncio
async def test_a_text_turn_carries_no_voice_fields():
    """`str` alone is a text turn: its string is the answer, not a silent reply."""
    captured: dict = {}

    async def rec(context: HookContext) -> HookResult:
        if context.event == HookEvent.STOP:
            captured.update(context.event_data)
        return HookResult()

    manager = HookManager(search_dirs=[])
    manager.add_hook(rec, events=[HookEvent.STOP])

    agent = _text_agent("A plain turn.")
    agent.output_type = str
    await run_agent(
        agent=agent,
        message="hi",
        message_history=[],
        limiter=LLMLimiter(),
        hook_manager=manager,
    )

    assert captured["spoken"] is None
    assert captured["output"] == "A plain turn."


@pytest.mark.asyncio
async def test_a_structured_emotion_does_not_leak_into_the_next_turn():
    """The tone is bound for this turn; the next top-level run starts empty, so
    a legacy reply without an emotion of its own does not inherit it."""
    from zrb.llm.contracts.shared.ambient_state import get_current_reply_emotion

    manager = HookManager(search_dirs=[])
    await run_agent(
        agent=_voice_agent(
            SpokenReply(spoken="Done.", body="Detail.", emotion="happy")
        ),
        message="hi",
        message_history=[],
        limiter=LLMLimiter(),
        hook_manager=manager,
    )
    assert get_current_reply_emotion() == "happy"

    await run_agent(
        agent=_text_agent("A plain turn."),
        message="again",
        message_history=[],
        limiter=LLMLimiter(),
        hook_manager=manager,
    )

    assert get_current_reply_emotion() == ""


@pytest.mark.asyncio
async def test_a_voice_turn_keeps_the_output_call_it_made():
    """The record keeps what the model wrote: the answer is the call's
    arguments, and a rendered copy beside it would be a second thing to keep in
    step with the first."""
    args = {"spoken": "The parser is fixed.", "body": "`_KEY_RE` was wrong."}
    history = [
        ModelRequest(parts=[UserPromptPart("hi")]),
        ModelResponse(
            parts=[
                ToolCallPart(tool_name=OUTPUT_TOOL_NAME, args=args, tool_call_id="f1")
            ]
        ),
        ModelRequest(
            parts=[
                ToolReturnPart(
                    tool_name=OUTPUT_TOOL_NAME,
                    content="Final result processed.",
                    tool_call_id="f1",
                )
            ]
        ),
    ]

    _, new_history = await run_agent(
        agent=_voice_agent(SpokenReply(**args), history),
        message="hi",
        message_history=[],
        limiter=LLMLimiter(),
        hook_manager=HookManager(search_dirs=[]),
    )

    calls = [
        part
        for message in new_history
        for part in message.parts
        if getattr(part, "tool_name", None) == OUTPUT_TOOL_NAME
        and getattr(part, "part_kind", None) == "tool-call"
    ]
    assert len(calls) == 1
    assert calls[0].args == args
