"""Building the agent and applying model settings defaults.

`create_agent` resolves the model, wraps each tool and toolset via
`tool_wrapper.py`, and applies timeout, reasoning, and capability defaults.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any, cast

from zrb.config.config import CFG
from zrb.llm.contracts.config.model_resolver import resolve_configured_model
from zrb.llm.contracts.util.capabilities import model_capabilities
from zrb.llm.contracts.util.prompt import expand_prompt
from zrb.llm.engine.agent.run.error_classifier import add_credential_hint
from zrb.llm.engine.agent.tool_wrapper import (  # noqa: F401
    create_safe_wrapper,
    safe_copy_result,
    wrap_tool,
    wrap_toolset,
)
from zrb.util.signature import can_take_positional

if TYPE_CHECKING:
    from collections.abc import Awaitable, Sequence

    from pydantic_ai import Agent, Tool
    from pydantic_ai.capabilities import AbstractCapability
    from pydantic_ai.messages import ModelMessage
    from pydantic_ai.models import Model
    from pydantic_ai.output import OutputDataT, OutputSpec
    from pydantic_ai.settings import ModelSettings
    from pydantic_ai.tools import ToolFuncEither
    from pydantic_ai.toolsets import AbstractToolset

    HistoryProcessor = Callable[..., Awaitable[list[ModelMessage]]]


def create_agent(
    model: "Model | str | None" = None,
    system_prompt: str = "",
    tools: list["Tool | ToolFuncEither"] | None = None,
    toolsets: list["AbstractToolset[None]"] | None = None,
    model_settings: "ModelSettings | None" = None,
    history_processors: list["HistoryProcessor"] | None = None,
    capabilities: "list[AbstractCapability[Any]] | None" = None,
    output_type: "OutputSpec[OutputDataT]" = str,
    retries: int | None = None,
    yolo: bool | Callable[..., bool] = False,
    resolve_model: bool = True,
) -> "Agent[None, Any]":
    """Construct a pydantic-ai `Agent` with wrapped toolsets and configured defaults."""
    # lazy: heavy third-party
    from pydantic_ai import Agent, DeferredToolRequests

    # lazy: heavy third-party — the capability is a pydantic-ai class.
    from zrb.llm.capabilities.tool.search_tool import SearchToolDeclaration

    _disable_pydantic_ai_banner()

    effective_system_prompt = expand_prompt(system_prompt)
    effective_toolsets = _assemble_toolsets(tools, toolsets, yolo)
    final_output_type = (
        output_type if yolo is True else output_type | DeferredToolRequests
    )

    if model is None:
        model = CFG.LLM_MODEL

    final_model = resolve_configured_model(model) if resolve_model else model
    effective_retries = retries if retries is not None else CFG.LLM_TOOL_MAX_RETRIES
    effective_model_settings = _apply_request_timeout(
        _apply_reasoning_defaults(
            _apply_capability_constraints(model, final_model, model_settings),
            model if isinstance(model, str) else final_model,
        )
    )

    try:
        agent: "Agent[None, Any]" = Agent(
            model=final_model,
            deps_type=type(None),
            output_type=cast("OutputSpec[Any]", final_output_type),
            instructions=effective_system_prompt,
            toolsets=effective_toolsets,
            model_settings=effective_model_settings,
            capabilities=[*(capabilities or []), SearchToolDeclaration()],
            retries={"tools": effective_retries, "output": effective_retries},
        )
    except Exception as e:
        raise add_credential_hint(e)
    setattr(agent, "zrb_history_processors", history_processors or [])
    return agent


def _assemble_toolsets(
    tools: "Sequence[Tool | ToolFuncEither] | None",
    toolsets: "Sequence[AbstractToolset[None]] | None",
    yolo: "bool | Callable[..., bool]",
) -> "list[AbstractToolset[None]]":
    """Wrap toolsets and loose tools, then apply approval gating."""
    # lazy: heavy third-party
    from pydantic_ai.toolsets import FunctionToolset

    effective = [wrap_toolset(t) for t in toolsets or []]
    safe_tools = [wrap_tool(t, guarded=False) for t in tools or []]
    if safe_tools:
        effective.append(
            wrap_toolset(
                FunctionToolset(tools=safe_tools, max_retries=CFG.LLM_TOOL_MAX_RETRIES)
            )
        )
    if yolo is True:
        return effective
    if callable(yolo):
        decide = _with_tool_args(yolo)
        return [
            ts.approval_required(lambda ctx, tool_def, args: not decide(tool_def, args))
            for ts in effective
        ]
    return [ts.approval_required() for ts in effective]


def _with_tool_args(decide: "Callable[..., bool]") -> "Callable[..., bool]":
    """Adapt a per-call `yolo` callable to the `(tool_def, args)` gate signature."""
    if can_take_positional(decide, 2, if_unknown=False):
        return decide
    return lambda tool_def, args: decide(tool_def)


def _disable_pydantic_ai_banner() -> None:
    """Keep pydantic-ai's first-run Logfire banner out of zrb's terminal output."""
    # lazy: heavy third-party
    import pydantic_ai

    pydantic_ai.BANNER_ENABLED = False


def _apply_request_timeout(
    model_settings: "ModelSettings | None",
) -> "ModelSettings | None":
    """Apply ``CFG.LLM_REQUEST_TIMEOUT`` when the caller did not specify a timeout."""
    timeout_ms = CFG.LLM_REQUEST_TIMEOUT
    if timeout_ms <= 0:
        return model_settings
    if model_settings is None:
        return {"timeout": timeout_ms / 1000}
    if "timeout" in model_settings:
        return model_settings
    return {**model_settings, "timeout": timeout_ms / 1000}


def _apply_reasoning_defaults(
    model_settings: "ModelSettings | None",
    model: "Model | str | None",
) -> "ModelSettings | None":
    """Default to visible reasoning and warm prompt caches; caller keys win."""
    defaults: dict[str, Any] = {
        "openai_reasoning_summary": "auto",
        "openai_prompt_cache_retention": "24h",
        "anthropic_cache": "5m",
    }
    if CFG.LLM_THINKING is not None:
        defaults["thinking"] = CFG.LLM_THINKING
    elif model_capabilities.get(model).supports_thinking_summary:
        defaults["thinking"] = True
    if model_settings is None:
        return cast("ModelSettings", defaults)
    return cast("ModelSettings", {**defaults, **model_settings})


def _apply_capability_constraints(
    model: "Model | str | None",
    final_model: "Model | str | None",
    model_settings: "ModelSettings | None",
) -> "ModelSettings | None":
    """Map ``supports_parallel_tool_calls=False`` to ``parallel_tool_calls=False``."""
    capabilities = model_capabilities.get(
        model if isinstance(model, str) else final_model
    )
    if capabilities.supports_parallel_tool_calls is not False:
        return model_settings
    if model_settings is None:
        return {"parallel_tool_calls": False}
    if "parallel_tool_calls" in model_settings:
        return model_settings
    return {**model_settings, "parallel_tool_calls": False}
