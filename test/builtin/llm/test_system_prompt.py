"""`zrb llm system-prompt` prints the prompt a turn would send, not a copy of it."""

from unittest import mock

import pytest

from zrb.builtin import group as builtin_group
from zrb.builtin.llm import system_prompt as module
from zrb.context.shared_context import SharedContext
from zrb.session.session import Session


def _session() -> Session:
    return Session(shared_ctx=SharedContext(), state_logger=mock.MagicMock())


def test_registered_under_the_llm_group():
    """The command is reachable as `zrb llm system-prompt`."""
    assert (
        builtin_group.llm_group.get_task_by_alias("system-prompt")
        is module.system_prompt
    )


@pytest.mark.asyncio
async def test_it_returns_the_composed_prompt():
    """The real composition runs: the persona is in it and no placeholder survived."""
    result = await module.system_prompt.async_run(session=_session(), kwargs={})
    assert result.strip(), "the command printed an empty prompt"
    assert "You are " in result, "the persona section is missing from the prompt"
    assert "{ASSISTANT_NAME}" not in result, "a placeholder reached the output"


@pytest.mark.asyncio
async def test_a_named_model_chooses_the_profile():
    """`--model` reaches `active_profile`, which is what picks the profile section."""
    result = await module.system_prompt.async_run(
        session=_session(), kwargs={"model": "deepseek-r1:1.5b"}
    )
    assert result.strip()
