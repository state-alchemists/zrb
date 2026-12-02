"Prompt hook — one of the two LLM-backed hook types (the other, the agent"

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from zrb.llm.capabilities.hook.contracts.interface import HookContext, HookResult
from zrb.llm.capabilities.hook.contracts.schema import PromptHookConfig
from zrb.llm.capabilities.hook.contracts.types import HookEvent
from zrb.llm.capabilities.hook.execution.creator import (
    create_prompt_hook,
    run_llm_hook,
)
from zrb.llm.capabilities.hook.manager import HookManager
from zrb.llm.contracts.shared.agent_state import is_current_run_nested


def _agent_returning(output):
    "Build a patchable pydantic_ai.Agent whose run() returns `output`."
    agent_instance = MagicMock()
    agent_instance.run = AsyncMock(return_value=MagicMock(output=output))
    agent_cls = MagicMock(return_value=agent_instance)
    return agent_cls


def _patched_agent(agent_cls):
    "Patch in *agent_cls* as pydantic_ai.Agent with a stub model resolver."
    return (
        patch("zrb.llm.capabilities.hook.execution.creator.resolve_configured_model"),
        patch.dict("sys.modules", {"pydantic_ai": MagicMock(Agent=agent_cls)}),
    )


@pytest.mark.asyncio
async def test_prompt_hook_no_model_configured():
    "With no model on the config and CFG.LLM_MODEL empty, the hook fails fast."
    config = PromptHookConfig(user_prompt_template="hi", model=None)
    hook = create_prompt_hook(config)
    context = HookContext(event=HookEvent.USER_PROMPT_SUBMIT, event_data={})

    with patch("zrb.llm.capabilities.hook.execution.creator.CFG") as mock_cfg:
        mock_cfg.LLM_MODEL = ""
        result = await hook(context)

    assert result.success is False
    assert "No LLM model" in (result.output or "")


@pytest.mark.asyncio
async def test_prompt_hook_plain_output_success():
    "A plain (non-JSON) agent output is returned with empty modifications, and"
    config = PromptHookConfig(
        user_prompt_template="Prompt was: {{prompt}}", model="fake-model"
    )
    hook = create_prompt_hook(config)
    context = HookContext(
        event=HookEvent.USER_PROMPT_SUBMIT, event_data={}, prompt="do it"
    )

    agent_cls = _agent_returning("plain answer")
    mock_config, mock_module = _patched_agent(agent_cls)
    with mock_config as mock_resolve_model, mock_module:
        mock_resolve_model.return_value = "resolved"
        result = await hook(context)

    assert result.success is True
    assert result.output == "plain answer"
    assert result.modifications == {}

    called_prompt = agent_cls.return_value.run.call_args.args[0]
    assert called_prompt == "Prompt was: do it"


@pytest.mark.asyncio
async def test_a_hooks_usage_line_names_the_model_that_served_it():
    "The hook's line names the model that answered, not the configured alias."
    config = PromptHookConfig(user_prompt_template="x", model="fake-model")
    hook = create_prompt_hook(config)
    context = HookContext(
        event=HookEvent.USER_PROMPT_SUBMIT, event_data={}, prompt="do it"
    )

    agent_cls = _agent_returning("ok")
    mock_config, mock_module = _patched_agent(agent_cls)
    with (
        mock_config as mock_resolve_model,
        mock_module,
        patch(
            "zrb.llm.capabilities.hook.execution.creator.record_agent_usage"
        ) as record,
    ):
        mock_resolve_model.return_value = "resolved"
        await hook(context)

    # The result's own response names the model that answered; passing the
    # configured alias by hand would group the spend under a model that never
    # ran. `record_agent_usage` reads it when the caller leaves it out.
    assert "model" not in record.call_args.kwargs


@pytest.mark.asyncio
async def test_prompt_hook_json_output_becomes_modifications():
    "A JSON-object agent output is parsed into modifications."
    config = PromptHookConfig(user_prompt_template="x", model="fake-model")
    hook = create_prompt_hook(config)
    context = HookContext(event=HookEvent.USER_PROMPT_SUBMIT, event_data={})

    mock_config, mock_module = _patched_agent(_agent_returning('{"decision": "block"}'))
    with mock_config as mock_resolve_model, mock_module:
        mock_resolve_model.return_value = "resolved"
        result = await hook(context)

    assert result.success is True
    assert result.modifications == {"decision": "block"}


@pytest.mark.asyncio
async def test_prompt_hook_malformed_json_output_stays_plain():
    "Output that looks like JSON ({...}) but doesn't parse keeps empty"
    config = PromptHookConfig(user_prompt_template="x", model="fake-model")
    hook = create_prompt_hook(config)
    context = HookContext(event=HookEvent.USER_PROMPT_SUBMIT, event_data={})

    mock_config, mock_module = _patched_agent(_agent_returning("{not valid json}"))
    with mock_config as mock_resolve_model, mock_module:
        mock_resolve_model.return_value = "resolved"
        result = await hook(context)

    assert result.success is True
    assert result.modifications == {}


@pytest.mark.asyncio
async def test_prompt_hook_exception_returns_failure():
    "An error while running the agent is caught and returned as failure."
    config = PromptHookConfig(user_prompt_template="x", model="fake-model")
    hook = create_prompt_hook(config)
    context = HookContext(event=HookEvent.USER_PROMPT_SUBMIT, event_data={})

    mock_config, mock_module = _patched_agent(
        MagicMock(side_effect=RuntimeError("nope"))
    )
    with mock_config as mock_resolve_model, mock_module:
        mock_resolve_model.return_value = "resolved"
        result = await hook(context)

    assert result.success is False
    assert "nope" in (result.output or "")


@pytest.mark.asyncio
async def test_a_hooks_run_is_marked_nested_while_it_runs():
    "A hook's agent runs with no user waiting on it, so the events it fires are not"
    "the turn's. The mark says so for as long as it runs — that is what a listener"
    "reading the payload, or the ambient value, decides whether to paint from."
    config = PromptHookConfig(user_prompt_template="x", model="fake-model")
    hook = create_prompt_hook(config)
    context = HookContext(event=HookEvent.USER_PROMPT_SUBMIT, event_data={})

    manager = HookManager(search_dirs=[])
    payloads = []

    async def capture(hook_context):
        payloads.append(dict(hook_context.event_data))
        return HookResult()

    manager.add_hook(capture, events=[HookEvent.PRE_TOOL_USE])
    ambient = []

    async def run(prompt):
        ambient.append(is_current_run_nested())
        await manager.execute_hooks(HookEvent.PRE_TOOL_USE, {"tool": "Remember"})
        return MagicMock(output="ok")

    agent = MagicMock()
    agent.run = run
    with (
        patch(
            "zrb.llm.capabilities.hook.execution.creator.create_agent",
            return_value=agent,
        ),
        patch(
            "zrb.llm.capabilities.hook.execution.creator.resolve_configured_model",
            return_value="resolved",
        ),
    ):
        result = await hook(context)

    assert result.success is True
    assert ambient == [True]
    assert payloads == [{"tool": "Remember", "nested_run": True}]
    assert is_current_run_nested() is False  # the mark ends with the run


@pytest.mark.asyncio
async def test_a_failed_hook_run_does_not_leave_the_mark_behind():
    "A mark that outlived its run would mute the face for the rest of the session."
    config = PromptHookConfig(user_prompt_template="x", model="fake-model")
    hook = create_prompt_hook(config)
    context = HookContext(event=HookEvent.USER_PROMPT_SUBMIT, event_data={})

    async def run(prompt):
        raise RuntimeError("boom")

    agent = MagicMock()
    agent.run = run
    with (
        patch(
            "zrb.llm.capabilities.hook.execution.creator.create_agent",
            return_value=agent,
        ),
        patch(
            "zrb.llm.capabilities.hook.execution.creator.resolve_configured_model",
            return_value="resolved",
        ),
    ):
        result = await hook(context)

    assert result.success is False
    assert is_current_run_nested() is False


@pytest.mark.asyncio
async def test_a_hook_on_the_runs_own_model_keeps_its_endpoint_and_key():
    """A run given its own model object never put its credentials in the config.
    The hook builds a model of its own — the object's client belongs to the
    caller's loop — but on the run's endpoint and key, not the config's."""
    from pydantic_ai.models.openai import OpenAIChatModel
    from pydantic_ai.providers.openai import OpenAIProvider

    from zrb.llm.contracts.shared.agent_state import current_model

    run_model = OpenAIChatModel(
        model_name="gpt-4o",
        provider=OpenAIProvider(
            base_url="https://run.example/v1", api_key="run-secret"
        ),
    )
    result = MagicMock(output="done")
    result.new_messages.return_value = []
    agent = MagicMock()
    agent.run = AsyncMock(return_value=result)
    token = current_model.set(run_model)
    try:
        with (
            patch(
                "zrb.llm.capabilities.hook.execution.creator.create_agent",
                return_value=agent,
            ) as create,
            patch("zrb.llm.capabilities.hook.execution.creator.record_agent_usage"),
            patch(
                "zrb.llm.capabilities.hook.execution.creator.record_standalone_requests"
            ),
        ):
            hook_result = await run_llm_hook(
                kind="agent", model=None, system_prompt="s", user_prompt="u"
            )
    finally:
        current_model.reset(token)

    built = create.call_args.kwargs["model"]
    assert built is not run_model
    assert built.model_name == "gpt-4o"
    assert built.provider.client.api_key == "run-secret"
    assert str(built.provider.client.base_url).rstrip("/") == ("https://run.example/v1")
    assert hook_result.success is True
