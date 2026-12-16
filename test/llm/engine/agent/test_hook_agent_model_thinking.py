"""An agent hook's model and thinking: the deployment's key, else the config.

`create_agent_hook` resolves both before `run_llm_hook` builds the agent, in the
order per-hook key, then the config's own value, then the fallback `run_llm_hook`
already had (the current run's model; the global `LLM_THINKING` for thinking).
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models.function import FunctionModel

from zrb.config.config import CFG
from zrb.llm.capabilities.hook.builtin.finish_nudge import (
    create_finish_nudge_hook_config,
)
from zrb.llm.capabilities.hook.contracts.interface import HookContext
from zrb.llm.capabilities.hook.contracts.schema import AgentHookConfig
from zrb.llm.capabilities.hook.contracts.types import HookEvent
from zrb.llm.contracts.shared.request_log import read_requests
from zrb.llm.engine.agent.hook_agent import create_agent_hook

_RUN = "zrb.llm.capabilities.hook.execution.creator"
_PREFIX = CFG.ENV_PREFIX


async def _run_hook(config: AgentHookConfig, *, current_model: str | None = None):
    """Run the hook against a stub `create_agent`; return that stub's mock."""
    agent_cls = MagicMock()
    agent_cls.return_value.run = AsyncMock(return_value=MagicMock(output="ok"))
    context = HookContext(event=HookEvent.NOTIFICATION, event_data={"a": 1})
    with (
        patch(f"{_RUN}.resolve_configured_model", side_effect=lambda model: model),
        patch(f"{_RUN}.create_agent", agent_cls),
        patch(f"{_RUN}.record_agent_usage"),
        patch(f"{_RUN}.record_standalone_requests"),
        patch(f"{_RUN}.get_current_model", return_value=current_model),
    ):
        result = await create_agent_hook(config, config.name or "")(context)
    assert result.success is True
    return agent_cls


@pytest.mark.asyncio
async def test_the_hooks_own_model_key_beats_the_config_model(monkeypatch):
    monkeypatch.setenv(f"{_PREFIX}_LLM_HOOK_MEMORY_REVIEWER_MODEL", "cheap-model")
    config = AgentHookConfig(
        system_prompt="sp", model="small-model", name="memory-reviewer"
    )

    agent_cls = await _run_hook(config, current_model="run-model")

    assert agent_cls.call_args.kwargs["model"] == "cheap-model"


@pytest.mark.asyncio
async def test_the_config_model_is_next_and_the_current_model_last(monkeypatch):
    monkeypatch.delenv(f"{_PREFIX}_LLM_HOOK_MEMORY_REVIEWER_MODEL", raising=False)
    config = AgentHookConfig(
        system_prompt="sp", model="small-model", name="memory-reviewer"
    )
    agent_cls = await _run_hook(config, current_model="run-model")
    assert agent_cls.call_args.kwargs["model"] == "small-model"

    bare = AgentHookConfig(system_prompt="sp", name="memory-reviewer")
    agent_cls = await _run_hook(bare, current_model="run-model")
    assert agent_cls.call_args.kwargs["model"] == "run-model"


@pytest.mark.asyncio
async def test_the_hooks_own_thinking_key_beats_the_config_thinking(monkeypatch):
    monkeypatch.setenv(f"{_PREFIX}_LLM_HOOK_MEMORY_REVIEWER_THINKING", "off")
    config = AgentHookConfig(
        system_prompt="sp", model="m", thinking="high", name="memory-reviewer"
    )

    agent_cls = await _run_hook(config)

    assert agent_cls.call_args.kwargs["model_settings"] == {"thinking": False}


@pytest.mark.asyncio
async def test_the_config_thinking_is_next_and_nothing_last(monkeypatch):
    monkeypatch.delenv(f"{_PREFIX}_LLM_HOOK_MEMORY_REVIEWER_THINKING", raising=False)
    config = AgentHookConfig(
        system_prompt="sp", model="m", thinking="high", name="memory-reviewer"
    )
    agent_cls = await _run_hook(config)
    assert agent_cls.call_args.kwargs["model_settings"] == {"thinking": "high"}

    unset = AgentHookConfig(system_prompt="sp", model="m", name="memory-reviewer")
    agent_cls = await _run_hook(unset)
    assert "model_settings" not in agent_cls.call_args.kwargs


@pytest.mark.asyncio
async def test_a_hook_file_hook_ignores_the_builtin_keys(monkeypatch):
    """A hook with no registered name reads no `LLM_HOOK_<NAME>_*` key."""
    monkeypatch.setenv(f"{_PREFIX}_LLM_HOOK_MEMORY_REVIEWER_MODEL", "cheap-model")
    config = AgentHookConfig(system_prompt="sp", model="file-model", thinking=False)

    agent_cls = await _run_hook(config)

    assert agent_cls.call_args.kwargs["model"] == "file-model"
    assert agent_cls.call_args.kwargs["model_settings"] == {"thinking": False}


@pytest.mark.asyncio
async def test_the_finish_nudge_judge_reads_its_own_keys(monkeypatch):
    """The judge's config names itself, so its keys reach it; its own model
    setting (`LLM_FINISH_NUDGE_MODEL`) is what the key falls back to."""
    monkeypatch.setattr(CFG, "LLM_FINISH_NUDGE_MODEL", "judge-model", raising=False)
    monkeypatch.delenv(f"{_PREFIX}_LLM_HOOK_FINISH_NUDGE_MODEL", raising=False)
    agent_cls = await _run_hook(create_finish_nudge_hook_config())
    assert agent_cls.call_args.kwargs["model"] == "judge-model"

    monkeypatch.setenv(f"{_PREFIX}_LLM_HOOK_FINISH_NUDGE_MODEL", "cheaper-judge")
    monkeypatch.setenv(f"{_PREFIX}_LLM_HOOK_FINISH_NUDGE_THINKING", "false")
    agent_cls = await _run_hook(create_finish_nudge_hook_config())
    assert agent_cls.call_args.kwargs["model"] == "cheaper-judge"
    assert agent_cls.call_args.kwargs["model_settings"] == {"thinking": False}


@pytest.mark.asyncio
async def test_a_per_hook_model_is_the_model_on_the_request_rows(tmp_path, monkeypatch):
    """The rows name the model that answered, so a cost report stays right."""
    monkeypatch.setattr(CFG, "LLM_USAGE_DIR", str(tmp_path), raising=False)
    monkeypatch.setenv(f"{_PREFIX}_LLM_HOOK_MEMORY_REVIEWER_MODEL", "cheap-model")

    def answer(_messages, _info):
        return ModelResponse(parts=[TextPart(content="nothing")])

    config = AgentHookConfig(
        system_prompt="sp", model="small-model", name="memory-reviewer"
    )
    context = HookContext(event=HookEvent.NOTIFICATION, event_data={"a": 1})
    with patch(
        f"{_RUN}.resolve_configured_model",
        side_effect=lambda name: FunctionModel(answer, model_name=name),
    ):
        result = await create_agent_hook(config, "memory-reviewer")(context)

    assert result.success is True
    rows = read_requests()
    assert rows, "the hook's request was not logged"
    assert {row.model for row in rows} == {"cheap-model"}
    assert {row.hook for row in rows} == {"memory-reviewer"}
