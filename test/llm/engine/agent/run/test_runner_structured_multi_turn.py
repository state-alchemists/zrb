"""Multi-turn voice history, empty structured replies, and text-only follow-ups.

A completed voice turn stores its `final_result` call and acknowledgement
request, so the next turn's prompt is merged onto that acknowledgement. These
tests pin that Stop hooks still see the user's prompt on Turn 2+ and on Stop
continuations, that an explicit all-empty `SpokenReply` is not retried as a
blank completion, and that a subsequent text-only run flattens stored
`final_result` calls before calling the model.
"""

import json
from unittest.mock import MagicMock

import pytest
from pydantic_ai import Agent, AgentRunResultEvent
from pydantic_ai.messages import TextPart, ToolCallPart, UserPromptPart
from pydantic_ai.models.function import (
    AgentInfo,
    DeltaToolCall,
    DeltaToolCalls,
    FunctionModel,
)

from zrb.llm.capabilities.hook.contracts.interface import HookContext, HookResult
from zrb.llm.capabilities.hook.contracts.types import HookEvent
from zrb.llm.capabilities.hook.manager import HookManager
from zrb.llm.contracts.config.limiter import LLMLimiter
from zrb.llm.contracts.util.spoken_reply import OUTPUT_TOOL_NAME, SpokenReply
from zrb.llm.engine.agent.run.runner import run_agent


def _voice_stream(payload_for_call):
    """Build a `FunctionModel` stream function emitting one `final_result` call."""
    calls = 0

    async def stream_fn(messages, info: AgentInfo):
        nonlocal calls
        calls += 1
        payload = json.dumps(payload_for_call(calls))
        yield DeltaToolCalls(
            {
                0: DeltaToolCall(
                    name=OUTPUT_TOOL_NAME,
                    json_args=payload,
                    tool_call_id=f"f{calls}",
                )
            }
        )

    return stream_fn


@pytest.mark.asyncio
async def test_second_voice_turn_keeps_its_user_prompt_in_stop_turn_payload():
    """Turn 1 ends with the `final_result` acknowledgement request, so Turn 2's
    prompt is merged into it. `payload['turn']` on Turn 2 must still carry that
    user prompt so Stop hooks (`finish-nudge`, `memory-reviewer`) see it."""
    stream_fn = _voice_stream(
        lambda n: {"spoken": f"Answer {n}.", "body": f"Body {n}.", "emotion": "happy"}
    )
    captured: list[dict] = []

    async def rec(context: HookContext) -> HookResult:
        if context.event == HookEvent.STOP:
            captured.append(dict(context.event_data))
        return HookResult()

    manager = HookManager(search_dirs=[])
    manager.add_hook(rec, events=[HookEvent.STOP])
    agent = Agent(FunctionModel(stream_function=stream_fn), output_type=SpokenReply)

    _, history1 = await run_agent(
        agent=agent,
        message="first question",
        message_history=[],
        limiter=LLMLimiter(),
        hook_manager=manager,
    )
    await run_agent(
        agent=agent,
        message="second question",
        message_history=history1,
        limiter=LLMLimiter(),
        hook_manager=manager,
    )

    assert len(captured) == 2
    turn2_user_texts = [
        part.content
        for msg in captured[1]["turn"]
        for part in getattr(msg, "parts", [])
        if isinstance(part, UserPromptPart)
    ]
    assert turn2_user_texts == ["second question"]


@pytest.mark.asyncio
async def test_stop_hook_continuation_after_voice_turn_keeps_prompt_in_turn():
    """When a Stop hook blocks a voice turn, `ensure_alternating_roles` merges
    the continuation prompt into Turn 1's `final_result` return; `commit_round`
    must still fold that continuation prompt into `payload['turn']`."""
    stream_fn = _voice_stream(
        lambda n: {"spoken": f"Round {n}.", "body": "", "emotion": ""}
    )
    captured: list[dict] = []

    async def block_once(context: HookContext) -> HookResult:
        if context.event == HookEvent.STOP:
            captured.append(dict(context.event_data))
            if len(captured) == 1:
                return HookResult.block("Run the tests before finishing.")
        return HookResult()

    manager = HookManager(search_dirs=[])
    manager.add_hook(block_once, events=[HookEvent.STOP])
    agent = Agent(FunctionModel(stream_function=stream_fn), output_type=SpokenReply)

    await run_agent(
        agent=agent,
        message="fix the bug",
        message_history=[],
        limiter=LLMLimiter(),
        hook_manager=manager,
    )

    assert len(captured) == 2
    assert len(captured[1]["turn"]) == 5
    turn_user_texts = [
        part.content
        for msg in captured[1]["turn"]
        for part in getattr(msg, "parts", [])
        if isinstance(part, UserPromptPart)
    ]
    assert turn_user_texts == ["fix the bug", "Run the tests before finishing."]


@pytest.mark.asyncio
async def test_all_empty_spoken_reply_is_accepted_without_empty_retry():
    """A structured `final_result` call naming every field empty is an explicit
    silent answer, not a provider blank completion to retry until failure."""
    agent = MagicMock()
    result = MagicMock()
    result.output = SpokenReply(spoken="", body="", emotion="")
    result.all_messages.return_value = []

    async def fake_run(*args, **kwargs):
        handler = kwargs.pop("event_stream_handler", None)

        async def events():
            yield AgentRunResultEvent(result=result)

        if handler is not None:
            await handler(MagicMock(), events())
        return result

    agent.run = fake_run

    captured: dict = {}

    async def rec(context: HookContext) -> HookResult:
        if context.event == HookEvent.STOP:
            captured.update(context.event_data)
        return HookResult()

    manager = HookManager(search_dirs=[])
    manager.add_hook(rec, events=[HookEvent.STOP])

    output, _ = await run_agent(
        agent=agent,
        message="hi",
        message_history=[],
        limiter=LLMLimiter(),
        hook_manager=manager,
    )

    assert output == ""
    assert (
        captured["output"] == 'final_result({"spoken": "", "body": "", "emotion": ""})'
    )


@pytest.mark.asyncio
async def test_text_only_turn_after_voice_turn_flattens_undeclared_output_calls():
    """Turning speech off (or delegating with parent history) runs an agent
    whose `output_type` is `str`; stored `final_result` calls must be flattened
    to rendered text before sending so no undeclared tool call reaches the model."""
    voice_stream = _voice_stream(
        lambda _: {"spoken": "Done.", "body": "Detail.", "emotion": "happy"}
    )
    seen_messages: list = []

    async def text_stream(messages, info: AgentInfo):
        seen_messages.extend(messages)
        yield "Plain follow-up."

    voice_agent = Agent(
        FunctionModel(stream_function=voice_stream), output_type=SpokenReply
    )
    text_agent = Agent(FunctionModel(stream_function=text_stream), output_type=str)
    manager = HookManager(search_dirs=[])

    _, voice_history = await run_agent(
        agent=voice_agent,
        message="first",
        message_history=[],
        limiter=LLMLimiter(),
        hook_manager=manager,
    )
    output, text_history = await run_agent(
        agent=text_agent,
        message="second",
        message_history=voice_history,
        limiter=LLMLimiter(),
        hook_manager=manager,
    )

    assert output == "Plain follow-up."
    sent_parts = [part for msg in seen_messages for part in msg.parts]
    assert not any(
        getattr(part, "tool_name", None) == OUTPUT_TOOL_NAME for part in sent_parts
    )
    assert any(
        isinstance(part, TextPart) and part.content == "> Done.\n\n---\n\nDetail."
        for part in sent_parts
    )
    # The flatten is send-only: stored history retains Turn 1's verbatim call so
    # turning speech back on later still shows the model its own past call.
    stored_parts = [part for msg in text_history for part in msg.parts]
    assert any(
        getattr(part, "part_kind", None) == "tool-call"
        and getattr(part, "tool_name", None) == OUTPUT_TOOL_NAME
        for part in stored_parts
    )


@pytest.mark.asyncio
async def test_a_voice_turn_after_a_text_only_turn_is_sent_the_stored_call():
    """Text-only flattening is send-only, so a voice turn later in the same
    conversation is sent its earlier `final_result` call rather than the
    rendered prose, and both prompts survive the text-only turn."""
    seen_messages: list = []

    async def voice_again_stream(messages, info: AgentInfo):
        seen_messages.extend(messages)
        payload = json.dumps({"spoken": "Third.", "body": "", "emotion": ""})
        yield DeltaToolCalls(
            {
                0: DeltaToolCall(
                    name=OUTPUT_TOOL_NAME, json_args=payload, tool_call_id="t1"
                )
            }
        )

    async def text_stream(messages, info: AgentInfo):
        yield "Plain follow-up."

    voice_agent = Agent(
        FunctionModel(
            stream_function=_voice_stream(
                lambda _: {"spoken": "Done.", "body": "Detail.", "emotion": "happy"}
            )
        ),
        output_type=SpokenReply,
    )
    text_agent = Agent(FunctionModel(stream_function=text_stream), output_type=str)
    voice_again_agent = Agent(
        FunctionModel(stream_function=voice_again_stream), output_type=SpokenReply
    )
    manager = HookManager(search_dirs=[])

    _, voice_history = await run_agent(
        agent=voice_agent,
        message="first",
        message_history=[],
        limiter=LLMLimiter(),
        hook_manager=manager,
    )
    _, text_history = await run_agent(
        agent=text_agent,
        message="second",
        message_history=voice_history,
        limiter=LLMLimiter(),
        hook_manager=manager,
    )
    await run_agent(
        agent=voice_again_agent,
        message="third",
        message_history=text_history,
        limiter=LLMLimiter(),
        hook_manager=manager,
    )

    sent_parts = [part for msg in seen_messages for part in msg.parts]
    assert any(
        isinstance(part, ToolCallPart) and part.tool_name == OUTPUT_TOOL_NAME
        for part in sent_parts
    ), "the voice turn was sent the rendered text instead of the stored call"
    assert not any(
        isinstance(part, TextPart) and part.content == "> Done.\n\n---\n\nDetail."
        for part in sent_parts
    )
    sent_prompts = [
        str(part.content) for part in sent_parts if isinstance(part, UserPromptPart)
    ]
    assert any("second" in prompt for prompt in sent_prompts)
    assert any("third" in prompt for prompt in sent_prompts)


@pytest.mark.asyncio
async def test_list_typed_text_only_agent_also_flattens_on_send():
    """`Agent(..., output_type=[str])` stores a list rather than a union; it
    still flattens stored `final_result` calls on send."""
    voice_stream = _voice_stream(
        lambda _: {"spoken": "Done.", "body": "Detail.", "emotion": "happy"}
    )
    seen_messages: list = []

    async def text_stream(messages, info: AgentInfo):
        seen_messages.extend(messages)
        yield "List output follow-up."

    voice_agent = Agent(
        FunctionModel(stream_function=voice_stream), output_type=SpokenReply
    )
    list_text_agent = Agent(
        FunctionModel(stream_function=text_stream), output_type=[str]
    )
    manager = HookManager(search_dirs=[])

    _, voice_history = await run_agent(
        agent=voice_agent,
        message="first",
        message_history=[],
        limiter=LLMLimiter(),
        hook_manager=manager,
    )
    output, _ = await run_agent(
        agent=list_text_agent,
        message="second",
        message_history=voice_history,
        limiter=LLMLimiter(),
        hook_manager=manager,
    )

    assert output == "List output follow-up."
    sent_parts = [part for msg in seen_messages for part in msg.parts]
    assert not any(
        getattr(part, "tool_name", None) == OUTPUT_TOOL_NAME for part in sent_parts
    )
