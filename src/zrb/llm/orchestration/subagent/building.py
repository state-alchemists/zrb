"""Builds a runnable sub-agent from a roster entry — the construction half
of `SubAgentManager`, split out so the manager itself stays a roster
resolver, not a roster-plus-factory.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from zrb.config.config import CFG
from zrb.context.any_context import AnyContext, zrb_print
from zrb.context.context import Context
from zrb.context.shared_context import SharedContext
from zrb.llm.capabilities.tool_call.batch_nudge import create_batch_nudge_processor
from zrb.llm.contracts.config.model_resolver import resolve_configured_model
from zrb.llm.contracts.shared.ambient_state import get_current_tool_session
from zrb.llm.contracts.shared.factory_resolver import resolve_factory_items
from zrb.llm.contracts.shared.sub_agent_build import SubAgentBuild
from zrb.llm.contracts.shared.tool_registry import tool_registry
from zrb.llm.contracts.shared.tool_resolver import (
    canonical_tool_name,
    resolve_tools_by_name,
    resolved_tool_name,
)
from zrb.llm.engine.agent.common import create_agent
from zrb.llm.engine.agent.run.tool_capabilities import (
    create_capability_map,
    register_tool_capabilities,
)
from zrb.llm.engine.summarizer import create_summarizer_history_processor
from zrb.llm.orchestration.resumed_session import create_resumed_chat_task
from zrb.llm.orchestration.subagent.definition import SubAgentDefinition
from zrb.llm.orchestration.subagent.parent_message import send_message_to_parent
from zrb.llm.orchestration.subagent.yolo import create_yolo_inheritance_checker

if TYPE_CHECKING:
    from collections.abc import Callable

    from pydantic_ai import Agent, Tool
    from pydantic_ai.tools import ToolFuncEither
    from pydantic_ai.toolsets import AbstractToolset

    from zrb.llm.orchestration.subagent.manager.manager import SubAgentManager
    from zrb.llm.orchestration.task.chat.task import LLMChatTask


class SubAgentBuilding:
    """Builds a runnable sub-agent from a definition in the roster.

    Composed by `SubAgentManager`, which owns the roster; this part owns
    turning one entry of that roster into an agent or an `LLMChatTask`.
    """

    def __init__(self, owner: "SubAgentManager") -> None:
        self._owner = owner

    def create_agent(
        self, name: str, ctx: AnyContext | None = None, yolo: bool | None = None
    ) -> "Agent[None, Any] | None":
        """Build a ready-to-run pydantic-ai agent from a sub-agent definition.

        Args:
            name: Sub-agent to build, resolved as in `get_agent_definition`.
            ctx: Task context supplying the tools and prompt state the agent
                inherits.
            yolo: Override for whether the agent may skip tool confirmation.
                Defaults to inheriting the parent's setting.

        Returns:
            The agent, or None when `name` matches no definition.
        """
        definition = self._owner.get_agent_definition(name)
        if not definition:
            return None
        if definition.agent_instance:
            return definition.agent_instance
        if definition.agent_factory:
            try:
                return definition.agent_factory()
            except Exception as e:
                if not _has_fallback_configuration(definition):
                    raise _create_factory_failure(name, e) from e
                CFG.LOGGER.debug(f"Sub-agent factory '{name}' failed: {e}")
        resolved = self.resolve_agent_build(definition, ctx, yolo)
        return _create_agent_from_build(name, resolved)

    def create_llm_chat_task(
        self, name: str, ctx: AnyContext | None = None
    ) -> "LLMChatTask | None":
        """Build an ``LLMChatTask`` from a prompt-based sub-agent definition.

        Returns ``None`` for definitions supplied as a pre-built agent or
        factory, whose task configuration cannot be reconstructed.
        """
        definition = self._owner.get_agent_definition(name)
        if not definition or definition.agent_instance or definition.agent_factory:
            return None

        resolved = self.resolve_agent_build(definition, ctx, yolo=None)
        # `resumed_session.py` names the chat task so that this package need not
        # import `task/`, which reaches this manager for its roster and
        # `@mentions`: importing it here would close a `subagent <-> task` cycle.
        return create_resumed_chat_task(
            resolved, definition.name, definition.description
        )

    def resolve_agent_build(
        self,
        definition: SubAgentDefinition,
        ctx: AnyContext | None,
        yolo: bool | None,
    ) -> "SubAgentBuild":
        """Resolve tools, toolsets, model, and system prompt for a definition."""
        if ctx is None:
            ctx = _create_default_context()
        tools = resolve_tools_by_name(
            definition.tools,
            self.get_tool_registry(),
            self._owner.tool_factory_overrides,
            ctx,
        )
        toolsets = self.get_all_toolsets(ctx)
        model = resolve_configured_model(definition.model)
        inherited_prompt = self._create_inherited_prompt(ctx, definition, model)
        return SubAgentBuild(
            model=model,
            system_prompt=_join_prompts(inherited_prompt, definition.system_prompt),
            tools=_remove_disallowed_tools(tools, definition.disallowed_tools),
            toolsets=toolsets,
            yolo=_resolve_yolo(yolo),
        )

    def get_tool_registry(self) -> "dict[str, Callable | Tool]":
        """Static tools keyed by name, including the shared zrb tools.

        The shared registry is resolved lazily on the first call, so the heavy
        tool imports still stay off ``import zrb``. Manually registered tools
        win name collisions with the shared set.
        """
        registry = dict(self._owner.tool_registry_overrides)
        for tool in tool_registry.get_tools():
            name = resolved_tool_name(tool)
            if name is not None:
                registry.setdefault(name, tool)
        return registry

    def get_tool_factories(
        self,
    ) -> "list[Callable[[AnyContext], Tool | ToolFuncEither | list[Tool | ToolFuncEither]]]":
        """Config-gated tool factories (memory, plan-mode, skill, ...). Public
        for the same reason as `get_tool_registry`."""
        return self._owner.tool_factory_overrides

    def get_all_toolsets(self, ctx: AnyContext) -> "list[AbstractToolset[None]]":
        """All toolsets including those resolved from factories."""
        return resolve_factory_items(
            self._owner.toolset_overrides, self._owner.toolset_factory_overrides, ctx
        )

    def _create_inherited_prompt(
        self,
        ctx: AnyContext,
        definition: SubAgentDefinition,
        model: Any,
    ) -> str:
        """Compose the named PromptManager sections for sub-agent inheritance.

        ``inherit_sections=None`` and ``[]`` both return ``""``: the first means
        no inheritance, the second an explicit opt-out. A non-empty list builds a
        temporary PromptManager scoped to those sections.
        """
        if not definition.inherit_sections:
            return ""
        # lazy: zrb internal (heavy via transitive) — PromptManager pulls in
        # skill_manager which pulls in hook_manager.
        from zrb.llm.capabilities.prompt.manager import PromptManager

        sections = list(definition.inherit_sections)
        pm = PromptManager(include_sections=sections)
        pm.model = model
        composed = _compose_or_report(
            lambda: pm.compose_prompt()(ctx).strip(), definition.name, sections
        )
        if composed is None:
            return ""
        if "system_context" not in sections:
            return composed
        # A single-turn agent, so live state costs no prompt-cache hit. The memory
        # block never travels: the store stays with the agent that owns it, and
        # `SearchMemory` is the door a definition opts into.
        live = _compose_or_report(
            lambda: pm.create_live_context_without_memory(ctx),
            definition.name,
            ["system_context"],
        )
        return f"{composed}\n\n{live}".strip() if live else composed


def _compose_or_report(
    compose: "Callable[[], str]", name: str, sections: list[str]
) -> "str | None":
    """The composed prompt piece, or None when composing raised.

    A failing renderer — a user prompt, a middleware — costs the piece it stood
    for, never the run. Both channels say so: the log keeps the record, and the
    console line (`zrb_print`, as the LSP start notice uses) is the one a person
    notices. Silence would not: a delegate that lost a section reads exactly like
    one that kept it.
    """
    try:
        return compose()
    except Exception as error:
        message = (
            f"Sub-agent '{name}' could not inherit {', '.join(sections)}: "
            f"{type(error).__name__}: {error}. It runs without that part of "
            "its prompt."
        )
        CFG.LOGGER.warning(message)
        zrb_print(f"  ✗ {message}", plain=True)
        return None


def _create_agent_from_build(name: str, resolved: SubAgentBuild) -> "Agent[None, Any]":
    # The tools are registered before the agent is built: the permission
    # inheritance checker reads the ambient map by name, and the cascade reads it
    # again after a call is deferred. An unregistered tool reads as UNKNOWN, so
    # an `edit:ask` rule misses it and a later `*:allow` answers.
    tools = [*resolved.tools, send_message_to_parent]
    register_tool_capabilities(create_capability_map(tools))
    # resolve_model=False: `resolved.model` is already resolved, and resolving it
    # again would fire model_getter/model_renderer twice.
    return create_agent(
        model=resolved.model,
        system_prompt=resolved.system_prompt,
        tools=tools,
        toolsets=resolved.toolsets,
        history_processors=[
            create_summarizer_history_processor(
                session_name=_create_archive_name_getter(name)
            ),
            # A delegated run spends the same tokens on a serial streak as the
            # parent does, so it gets the same reminder.
            create_batch_nudge_processor(),
        ],
        yolo=resolved.yolo,
        resolve_model=False,
    )


def _create_factory_failure(name: str, error: Exception) -> RuntimeError:
    """The error for a definition only its factory could build.

    Falling back from a factory-only definition would build an agent with no
    instructions and no tools, turning a transient factory failure into
    confident, broken delegation.
    """
    return RuntimeError(
        f"Sub-agent '{name}' could not be built: its agent factory failed: {error}"
    )


def _create_default_context() -> Context:
    return Context(
        shared_ctx=SharedContext(),
        task_name="sub-agent-task",
        color=0,
        icon="🤖",
    )


def _remove_disallowed_tools(tools: list, disallowed_names: list[str] | None) -> list:
    if not disallowed_names:
        return tools
    disallowed = {canonical_tool_name(name) for name in disallowed_names}
    return [tool for tool in tools if resolved_tool_name(tool) not in disallowed]


def _resolve_yolo(yolo: bool | None) -> "bool | Callable[..., bool]":
    """An explicit True/False wins; None reads the live parent state on each
    check, so toggles propagate. Compared with `is`, so an explicit False stays
    distinguishable from unset."""
    if yolo is True or yolo is False:
        return yolo
    return create_yolo_inheritance_checker()


def _join_prompts(*prompts: str) -> str:
    return "\n\n".join(prompt for prompt in prompts if prompt).strip()


def _create_archive_name_getter(name: str) -> "Callable[[], str | None]":
    """The archive key of a sub-agent run, resolved when compaction runs.

    Keyed by the delegation it belongs to, so a resumed roster entry is a new
    conversation. With no delegation in scope there is nothing to tell two runs
    apart, so the name is left to the summarizer's opening-message key rather
    than making every run of `name` append to one file.
    """

    def get_archive_name() -> str | None:
        session = get_current_tool_session()
        return f"subagent-{session}-{name}" if session else None

    return get_archive_name


def _has_fallback_configuration(definition: SubAgentDefinition) -> bool:
    """Whether *definition* can build a usable agent without its factory.

    A Python `get_agent` factory's definition often has an empty
    `system_prompt` because the factory supplies the agent, but it may still
    declare `tools` or `inherit_sections` that the fallback agent would use.
    Only a definition with none of the three has nothing to fall back to.
    """
    return bool(
        definition.system_prompt.strip()
        or definition.tools
        or definition.inherit_sections
    )
