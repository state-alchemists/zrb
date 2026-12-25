"""Where a UserPromptSubmit hook's ``additionalContext`` lands: the live-context block."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pydantic_ai import AgentRunResultEvent

from zrb.llm.capabilities.hook.contracts.interface import HookResult
from zrb.llm.capabilities.hook.contracts.types import HookEvent
from zrb.llm.capabilities.hook.manager import HookManager
from zrb.llm.contracts.config.limiter import LLMLimiter
from zrb.llm.contracts.util.live_context_block import split_live_context
from zrb.llm.engine.agent.run.runner import run_agent

from .test_runner_hooks import _run_from


async def _sent_message(message, hook_context, live_context=""):
    """The message `agent.run` receives when a UserPromptSubmit hook adds *hook_context*."""
    agent = MagicMock()
    mock_result = MagicMock()
    mock_result.output = "Result"
    mock_result.all_messages.return_value = []

    async def _gen(*args, **kwargs):
        yield AgentRunResultEvent(result=mock_result)

    agent.run = _run_from(_gen)

    manager = HookManager(search_dirs=[])

    async def prompt_hook(ctx):
        return HookResult(
            success=True, modifications={"additionalContext": hook_context}
        )

    manager.add_hook(prompt_hook, events=[HookEvent.USER_PROMPT_SUBMIT])

    limiter = MagicMock(spec=LLMLimiter)
    limiter.count_tokens.return_value = 10
    limiter.max_token_per_request = 1000
    limiter.get_effective_context_window.return_value = 1000
    limiter.fit_context_window.side_effect = lambda h, m, r, *args, **kwargs: h
    limiter.acquire = AsyncMock()

    with patch.object(agent, "run") as mock_run:
        mock_run.side_effect = _run_from(_gen)
        await run_agent(
            agent=agent,
            message=message,
            message_history=[],
            limiter=limiter,
            hook_manager=manager,
            live_context=live_context,
        )
        return mock_run.call_args[0][0]


@pytest.mark.asyncio
async def test_run_agent_user_prompt_context_rides_in_live_context():
    """The hook's context is a labelled live-context section; the typed text is verbatim."""
    live = "<live-context>\n- Time: 2026-01-01\n</live-context>"
    sent = await _sent_message("Hi", "PROMPT_CONTEXT", live)

    typed, block = split_live_context(sent)
    assert typed == "Hi"
    assert block is not None
    assert (
        '<hook-context source="UserPromptSubmit">\nPROMPT_CONTEXT\n</hook-context>'
        in block
    )
    assert "- Time: 2026-01-01" in block
    assert "PROMPT_CONTEXT" not in typed


@pytest.mark.asyncio
async def test_run_agent_user_prompt_context_without_live_context_makes_a_block():
    sent = await _sent_message("Hi", "PROMPT_CONTEXT")

    typed, block = split_live_context(sent)
    assert typed == "Hi"
    assert block == (
        "<live-context>\n"
        '<hook-context source="UserPromptSubmit">\nPROMPT_CONTEXT\n</hook-context>\n'
        "</live-context>"
    )
