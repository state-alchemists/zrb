"""The SessionStart hook's context is not stacked on a history that has it."""

import pytest
from pydantic_ai.messages import SystemPromptPart

from zrb.llm.capabilities.hook.contracts.interface import HookResult
from zrb.llm.capabilities.hook.contracts.types import HookEvent
from zrb.llm.capabilities.hook.manager import HookManager
from zrb.llm.engine.agent.run.runner import _run_startup_hooks


def _system_contents(history) -> list[str]:
    return [
        part.content
        for message in history
        for part in message.parts
        if isinstance(part, SystemPromptPart)
    ]


@pytest.mark.asyncio
async def test_session_start_context_is_not_stacked_on_a_history_that_has_it():
    """The turn's history is saved with the context in it, and SessionStart fires
    again next turn: answering with the same context must not add a copy each time."""
    manager = HookManager(search_dirs=[])

    async def session_start_hook(ctx):
        return HookResult(success=True, modifications={"additionalContext": "INIT"})

    manager.add_hook(session_start_hook, events=[HookEvent.SESSION_START])

    history: list = []
    for _ in range(3):
        _, history, _, _ = await _run_startup_hooks("hi", history, None, manager, "hi")

    assert _system_contents(history) == ["INIT"]


@pytest.mark.asyncio
async def test_session_start_context_that_changed_is_still_added():
    manager = HookManager(search_dirs=[])
    answers = iter(["FIRST", "SECOND"])

    async def session_start_hook(ctx):
        return HookResult(
            success=True, modifications={"additionalContext": next(answers)}
        )

    manager.add_hook(session_start_hook, events=[HookEvent.SESSION_START])

    history: list = []
    for _ in range(2):
        _, history, _, _ = await _run_startup_hooks("hi", history, None, manager, "hi")

    assert _system_contents(history) == ["SECOND", "FIRST"]
