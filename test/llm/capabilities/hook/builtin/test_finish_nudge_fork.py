"""The judge continues the turn's last request, on the turn's model.

It reads the conversation from the provider's cache, so its own request carries
only what the conversation does not show, and its word arrives in text.
"""

import pytest
from pydantic import BaseModel
from pydantic_ai.messages import ModelRequest, ModelResponse, TextPart, UserPromptPart

from zrb.llm.capabilities.hook.contracts.schema import AgentHookConfig
from zrb.llm.capabilities.hook.manager import HookManager
from zrb.llm.contracts.shared.prompt_text import get_prompt

from ..conftest import turn_snapshot

_TURN = [
    ModelRequest(parts=[UserPromptPart(content="Fix the parser and run its tests.")]),
    ModelResponse(parts=[TextPart(content="The parser is fixed.")]),
]


@pytest.mark.asyncio
async def test_the_judge_forks_the_turn(gate, stop, blocked):
    configs: list = []
    snapshot = turn_snapshot()
    with gate(report="unfinished — the tests were never run.", configs=configs) as (
        seen,
        _,
    ):
        manager = HookManager(search_dirs=[])
        results = await stop(
            manager,
            turn=_TURN,
            changed_paths=("parser.py",),
            turn_id="t1",
            last_request=snapshot,
        )

    config = configs[0]
    assert config.fork is snapshot
    assert config.output_type is None
    assert config.model is None
    assert config.system_prompt == get_prompt("finish_nudge")
    request = seen[0].event_data
    assert "began with this message:\n\nFix the parser and run its tests." in request
    assert "Files written through the file tools: parser.py" in request
    # The answer and the calls are in the conversation above; not repeated.
    assert "The parser is fixed." not in request
    assert "tool calls" not in request
    # The word is read off the reply's closing line.
    assert "the tests were never run" in blocked(results)[0].reason


@pytest.mark.asyncio
@pytest.mark.parametrize("last_request", [None, "not a snapshot"])
async def test_a_turn_without_a_recorded_request_is_not_judged(
    gate, stop, blocked, last_request
):
    """No request means no conversation to fork, so the gate passes the turn."""
    configs: list = []
    with gate(report="unfinished — x", configs=configs) as (seen, _):
        manager = HookManager(search_dirs=[])
        results = await stop(
            manager, turn=_TURN, turn_id="t1", last_request=last_request
        )

    assert configs == [] and seen == []
    assert blocked(results) == []


class _Shape(BaseModel):
    word: str


def test_a_forked_hook_cannot_ask_for_a_shape():
    """An output tool would change the tool list the fork shares with the turn."""
    with pytest.raises(ValueError, match="answers in text"):
        AgentHookConfig(system_prompt="judge", output_type=_Shape, fork=turn_snapshot())
