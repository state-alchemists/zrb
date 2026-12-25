"""A compaction at a turn's start finds the request the previous turn sent.

Whole turns run through zrb's own `create_agent` and `run_agent`, with the real
compaction processor, so the request is recorded exactly as a turn sends it:
history processors applied, fat tool results pruned once, at a turn's start.
"""

import pytest
from pydantic_ai.models.test import TestModel

from zrb.llm.capabilities.hook.builtin import BUILTIN_HOOK_FACTORIES
from zrb.llm.capabilities.hook.manager import HookManager
from zrb.llm.contracts.config.limiter import LLMLimiter
from zrb.llm.engine.agent.common import create_agent
from zrb.llm.engine.agent.run.runner import run_agent
from zrb.llm.engine.summarizer import create_summarizer_history_processor
from zrb.llm.engine.summarizer.history_summarizer import summary_flow


def dump() -> str:
    """Return a log far over the message threshold, so the next turn prunes it."""
    return "".join(f"line {i} of a very long log output\n" for i in range(800))


@pytest.mark.asyncio
async def test_a_result_pruned_at_the_next_turn_still_forks_its_request(
    monkeypatch, tmp_path
):
    """The last turn sent its fat result raw; this turn prunes it before the
    compaction looks. The request is found by the raw copy, not lost to the
    pruning, so the compaction forks instead of waiting."""
    monkeypatch.setattr(
        "zrb.llm.capabilities.hook.manager.manager.BUILTIN_HOOK_FACTORIES",
        tuple(
            factory
            for factory in BUILTIN_HOOK_FACTORIES
            if factory.name != "finish-nudge"
        ),
    )
    found: list = []
    real = summary_flow.find_compaction_fork

    def spy(messages, verbatim_source, model):
        found.append(real(messages, verbatim_source, model))
        return found[-1]

    monkeypatch.setattr(summary_flow, "find_compaction_fork", spy)
    model = TestModel(call_tools=["dump"], custom_output_text="done")
    processor = create_summarizer_history_processor(
        conversational_agent=create_agent(model=model, resolve_model=False),
        message_token_threshold=500,
        conversational_token_threshold=600,
        summary_window=1,
        session_name="pruned-fork",
        history_dir=str(tmp_path),
    )
    agent = create_agent(
        model=model,
        tools=[dump],
        yolo=True,
        resolve_model=False,
        history_processors=[processor],
    )
    history: list = []
    for message in ("one", "two"):
        _, history = await run_agent(
            agent=agent,
            message=message,
            message_history=history,
            limiter=LLMLimiter(),
            hook_manager=HookManager(search_dirs=[]),
        )

    assert found, "the second turn compacted"
    assert found[0] is not None, "the compaction waited instead of forking"
