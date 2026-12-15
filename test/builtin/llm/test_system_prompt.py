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
    registered = builtin_group.llm_group.get_task_by_alias("system-prompt")
    assert registered is module.system_prompt


@pytest.mark.asyncio
async def test_it_prints_the_composed_prompt_once(capsys):
    """One copy reaches stdout: a returned value would be printed again."""
    result = await module.system_prompt.async_run(session=_session(), kwargs={})
    assert result is None, "the runner prints a returned value; the file would hold two"
    out = capsys.readouterr().out
    assert out.strip(), "the command printed an empty prompt"
    assert "You are " in out, "the persona section is missing from the prompt"
    assert "{ASSISTANT_NAME}" not in out, "a placeholder reached the output"
    assert out.count("# Persona") == 1, "the prompt was printed more than once"


@pytest.mark.asyncio
async def test_a_named_model_chooses_the_profile(capsys):
    """`--model` reaches `active_profile`, which is what picks the profile section."""
    await module.system_prompt.async_run(
        session=_session(), kwargs={"model": "deepseek-r1:1.5b"}
    )
    assert capsys.readouterr().out.strip()


@pytest.mark.asyncio
async def test_the_chat_managers_model_is_put_back(capsys):
    """Inspecting with one model leaves the chat's manager as it was found."""
    from zrb.builtin.llm.chat import llm_chat

    before = llm_chat.prompt_manager.model
    await module.system_prompt.async_run(
        session=_session(), kwargs={"model": "some-model-for-inspection"}
    )
    assert llm_chat.prompt_manager.model == before
    assert capsys.readouterr().out.strip()


@pytest.mark.asyncio
async def test_a_prompt_appended_to_the_chat_manager_is_in_the_dump(capsys):
    """An init script's `append_prompt` on the chat manager reaches the output.

    A manager built fresh here would have missed it while `zrb llm chat` still
    sent it, so the two must agree.
    """
    from zrb.builtin.llm.chat import llm_chat

    sentinel = "SENTINEL-FROM-AN-INIT-SCRIPT"
    llm_chat.prompt_manager.append_prompt(sentinel)
    try:
        await module.system_prompt.async_run(session=_session(), kwargs={})
    finally:
        llm_chat.prompt_manager.remove_prompt(sentinel)
    assert sentinel in capsys.readouterr().out
