"""Resolution logic shared by `LLMTask` and `LLMChatTask`'s parts."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from zrb.llm.capabilities.prompt.manager import PromptManager
from zrb.llm.contracts.config.model_resolver import resolve_configured_model
from zrb.llm.contracts.shared.factory_resolver import resolve_factory_items
from zrb.llm.engine.agent.run.error_classifier import should_retry_error
from zrb.llm.engine.agent.run.skip_approval import create_skip_approval_decision
from zrb.llm.engine.agent.run.tool_capabilities import (
    create_capability_map,
    register_tool_capabilities,
)
from zrb.util.attr import get_attr, get_bool_attr
from zrb.util.string.name import get_random_name

if TYPE_CHECKING:
    from typing import TypeAlias

    from zrb.attr.type import BoolAttr, StrAttr, StrListAttr
    from zrb.context.any_context import AnyContext
    from zrb.llm.contracts.types import AbstractToolset, Model, Tool, ToolFuncEither
    from zrb.task.base.params import BaseTaskParams

    #: Builds tools for one run from the task context.
    ToolFactory: TypeAlias = Callable[
        [AnyContext], Tool | ToolFuncEither | list[Tool | ToolFuncEither]
    ]
    #: A model as a task stores it: rendered per context, or literal.
    ModelAttr: TypeAlias = (
        Callable[[AnyContext], Model | str | None] | Model | str | None
    )


def set_default_retry_if(kwargs: BaseTaskParams) -> None:
    """Make a task retry only errors the classifier does not call permanent."""
    if kwargs.get("retry_if") is None:
        kwargs["retry_if"] = should_retry_error


def create_default_prompt_manager(
    system_prompt: Callable[[AnyContext], str | None] | str | None,
    active_skills: StrListAttr | None,
) -> PromptManager:
    """A `PromptManager` holding only *system_prompt*, with no built-in sections."""
    return PromptManager(
        prompts=[system_prompt] if system_prompt else None,
        active_skills=active_skills,
        include_sections=[],
    )


def resolve_all_tools(
    ctx: AnyContext,
    tools: list[Tool | ToolFuncEither],
    tool_factories: list[ToolFactory],
) -> list[Tool | ToolFuncEither]:
    """Get all tools including those resolved from factories."""
    return resolve_factory_items(tools, tool_factories, ctx)


def resolve_all_toolsets(
    ctx: AnyContext,
    toolsets: list[AbstractToolset[None]],
    toolset_factories: list[Callable[[AnyContext], AbstractToolset[None]]],
) -> list[AbstractToolset[None]]:
    """Get all toolsets including those resolved from factories."""
    return resolve_factory_items(toolsets, toolset_factories, ctx)


def resolve_system_prompt(ctx: AnyContext, prompt_manager: PromptManager | None) -> str:
    """Compose the full system prompt for this run.

    Returns the empty string when the task has no prompt manager.
    """
    if prompt_manager is None:
        return ""
    compose_prompt = prompt_manager.compose_prompt()
    return compose_prompt(ctx)


def resolve_model(
    ctx: AnyContext,
    model: ModelAttr,
) -> str | Model:
    """The task's model, resolved against *ctx*, falling back to `CFG.LLM_MODEL`.

    A blank value counts as unset. An explicit name (e.g. from `/model`) is
    resolved against the configured provider credentials like the fallback; a
    `Model` passes through unchanged.
    """
    rendered_model = get_attr(ctx, model, None)
    if isinstance(rendered_model, str) and rendered_model.strip() == "":
        rendered_model = None
    return resolve_configured_model(rendered_model)


def resolve_conversation_name(
    ctx: AnyContext,
    conversation_name: StrAttr | None,
) -> str:
    """The configured conversation name, or a fresh random one when blank."""
    resolved = str(get_attr(ctx, conversation_name, ""))
    if resolved.strip() == "":
        resolved = get_random_name()
    return resolved


def resolve_skip_approval(
    ctx: AnyContext,
    yolo: BoolAttr,
    tools: "list[Tool | ToolFuncEither]",
    override: Callable[..., bool] | None = None,
) -> Callable[..., bool]:
    """The skip decision for a task whose yolo is a plain attribute.

    Registers the capability map the decision reads first: without it,
    `edit:ask` reads every tool as UNKNOWN and the later `*:allow` answers
    instead. Yolo is snapshotted — it is a `BoolAttr` here, not
    `LLMChatTask`'s live xcom.

    ``override`` is a task that brought its own decision (`dynamic_yolo`). Its
    map is registered all the same — the deferred cascade looks a tool up by
    name, and a task that registers nothing has every capability-keyed rule
    fall through — and the override is wrapped, so a hard ask is still refused
    before it answers.
    """
    cap_by_name = create_capability_map(tools)
    register_tool_capabilities(cap_by_name)
    if override is not None:
        return create_skip_approval_decision(cap_by_name, override)
    yolo_on = get_bool_attr(ctx, yolo, False)
    return create_skip_approval_decision(cap_by_name, lambda *_: yolo_on)
