"""The judge continues the turn's last request when it runs on the turn's model.

Forked, the judge reads the conversation from the provider's cache, so its own
request carries only what the conversation does not show, and its word arrives
in text. Anywhere the fork cannot share the cache it reads a digest, as before.
"""

import pytest
from pydantic_ai.messages import ModelRequest, ModelResponse, TextPart, UserPromptPart
from pydantic_ai.models import ModelRequestParameters
from pydantic_ai.models.test import TestModel

from zrb.llm.capabilities.hook.builtin.finish_nudge import FinishVerdict
from zrb.llm.capabilities.hook.contracts.schema import AgentHookConfig
from zrb.llm.capabilities.hook.manager import HookManager
from zrb.llm.contracts.shared.prompt_text import get_prompt
from zrb.llm.contracts.shared.request_fork import RequestSnapshot

_TURN = [
    ModelRequest(parts=[UserPromptPart(content="Fix the parser and run its tests.")]),
    ModelResponse(parts=[TextPart(content="The parser is fixed.")]),
]


def _snapshot() -> RequestSnapshot:
    return RequestSnapshot(
        model=TestModel(),
        messages=(_TURN[0],),
        response=_TURN[1],
        model_settings=None,
        parameters=ModelRequestParameters(),
    )


@pytest.mark.asyncio
async def test_on_the_turns_model_the_judge_forks_the_turn(gate, stop, blocked):
    configs: list = []
    snapshot = _snapshot()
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
    assert config.system_prompt == get_prompt("finish_nudge_fork")
    request = seen[0].event_data
    assert "began with this message:\n\nFix the parser and run its tests." in request
    assert "Files written through the file tools: parser.py" in request
    # The answer and the calls are in the conversation above; not repeated.
    assert "The parser is fixed." not in request
    assert "tool calls" not in request
    # The word is read off the reply's closing line.
    assert "the tests were never run" in blocked(results)[0].reason


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "setting",
    [
        {"fork": False},
        {"model": "openai:another-model"},
    ],
    ids=["switched-off", "another-model"],
)
async def test_the_judge_reads_a_digest_when_it_cannot_fork(gate, stop, setting):
    configs: list = []
    with gate(report="done", configs=configs, **setting) as (seen, _):
        manager = HookManager(search_dirs=[])
        await stop(manager, turn=_TURN, turn_id="t1", last_request=_snapshot())

    assert configs[0].fork is None
    assert configs[0].output_type is FinishVerdict
    assert "The assistant's final answer:\n\nThe parser is fixed." in (
        seen[0].event_data
    )


@pytest.mark.asyncio
async def test_a_payload_without_a_snapshot_reads_a_digest(gate, stop):
    configs: list = []
    with gate(report="done", configs=configs):
        manager = HookManager(search_dirs=[])
        await stop(manager, turn=_TURN, turn_id="t1", last_request="not a snapshot")

    assert configs[0].fork is None


def test_a_forked_hook_cannot_ask_for_a_shape():
    """An output tool would change the tool list the fork shares with the turn."""
    with pytest.raises(ValueError, match="answers in text"):
        AgentHookConfig(
            system_prompt="judge", output_type=FinishVerdict, fork=_snapshot()
        )
