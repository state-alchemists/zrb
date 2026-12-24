"""What the model is told about ``search_tools``, the one tool pydantic-ai builds.

Every tool zrb builds declares a ``purpose``, and an MCP server's schema is edited
to declare one, but ``search_tools`` belongs to neither: pydantic-ai emits it for
the tools marked ``defer_loading`` and assembles the definition inside its own
toolset, after zrb has wrapped the toolsets it wraps, so `add_optional_purpose`
never sees it. The model, told "Always fill this" by every other tool, writes the
line here too; the framework's validator answers ``extra_forbidden`` and the round
is spent again on the same context.

The same seam answers the other half. A deferred tool is withheld from the request
entirely — not sent, not listed, not named — so a model that needs one can only
guess the words its description would use. This replaces the framework's own
description with zrb's, and names the tools withheld from this request, which is
what turns a search into a choice rather than a guess.

A provider that runs tool search natively sends no definition of ours to edit, so
its own search tool is left alone.

Imported only where an agent is built: it loads pydantic-ai.
"""

from __future__ import annotations

from collections.abc import Set
from dataclasses import replace

from pydantic_ai import RunContext
from pydantic_ai.capabilities.abstract import (
    AbstractCapability,
    RawToolArgs,
    ValidatedToolArgs,
    WrapToolValidateHandler,
)
from pydantic_ai.messages import ToolCallPart
from pydantic_ai.models import ModelRequestContext
from pydantic_ai.tools import ToolDefinition

from zrb.llm.capabilities.tool.purpose import with_declared_purpose
from zrb.llm.contracts.util.tool_args import PURPOSE_ARGUMENT, parse_tool_args_value

SEARCH_TOOLS_NAME = "search_tools"
"""The name pydantic-ai reserves for the tool it emits for deferred tools."""

_DESCRIPTION = (
    "Find a tool this request does not show you. Search with the words the "
    "tool's own description would use, or with one exact name from the list; "
    "several queries are unioned. A found tool is real — call it through its "
    "normal contract. If nothing is found, do not retry: the operation is not "
    "here."
)
"""What the search is for, in zrb's words rather than the framework's."""


class SearchToolDeclaration(AbstractCapability[None]):
    """The ``search_tools`` definition zrb hands the model.

    A required ``purpose``, and the names of the tools this request withholds.
    """

    async def before_model_request(
        self, ctx: RunContext[None], request_context: ModelRequestContext
    ) -> ModelRequestContext:
        parameters = request_context.model_request_parameters
        withheld = withheld_tool_names(
            ctx, parameters.function_tools, parameters.revealed_tool_names
        )
        parameters.function_tools = [
            _declare_search_tool(tool, withheld) for tool in parameters.function_tools
        ]
        return request_context

    async def wrap_tool_validate(
        self,
        ctx: RunContext[None],
        *,
        call: ToolCallPart,
        tool_def: ToolDefinition,
        args: RawToolArgs,
        handler: WrapToolValidateHandler,
    ) -> ValidatedToolArgs:
        # Read by the narrator from the call's arguments; no tool body wants it.
        # `args` is a dict or the JSON string a provider streamed, and both reach
        # the framework's validator, which refuses a property it does not know.
        if call.tool_name == SEARCH_TOOLS_NAME:
            parsed = parse_tool_args_value(args)
            if parsed is not None and PURPOSE_ARGUMENT in parsed:
                args = {
                    name: value
                    for name, value in parsed.items()
                    if name != PURPOSE_ARGUMENT
                }
        return await handler(args)


def withheld_tool_names(
    ctx: RunContext[None],
    tools: list[ToolDefinition],
    revealed: Set[str] = frozenset(),
) -> list[str]:
    """Names a search can find here, sorted.

    A revealed tool is not one of them. The framework keeps a discovered tool's
    definition in ``function_tools`` with ``defer_loading`` still set, and carries
    that it is now visible on ``revealed_tool_names`` instead, so ``defer_loading``
    alone would go on naming a tool the model can already call.

    ``revealed`` is read rather than remembered: it is derived from the history's
    search results, so a compaction that drops the discovery takes the reveal with
    it and the name comes back here. That is the one answer that stays true —
    nothing is cached across requests.

    A tool under a capability that loads on demand is left out too: it is revealed
    by loading that capability, never by asking, so naming it would promise a
    search result that cannot come.
    """
    return sorted(
        tool.name
        for tool in tools
        if tool.defer_loading
        and tool.name != SEARCH_TOOLS_NAME
        and tool.name not in revealed
        and not _is_gated_by_a_capability(ctx, tool)
    )


def _is_gated_by_a_capability(ctx: RunContext[None], tool: ToolDefinition) -> bool:
    """Whether an on-demand capability decides when *tool* becomes available."""
    capability_id = tool.capability_id
    if capability_id is None:
        return False
    capability = ctx.capabilities.get(capability_id)
    return capability is not None and capability.defer_loading is True


def _declare_search_tool(tool: ToolDefinition, withheld: list[str]) -> ToolDefinition:
    """*tool* declaring ``purpose`` and naming *withheld*, when it is the search."""
    if tool.name != SEARCH_TOOLS_NAME:
        return tool
    description = _DESCRIPTION
    if withheld:
        description = f"{description} Withheld here: {', '.join(withheld)}."
    tool = replace(tool, description=description)
    schema = with_declared_purpose(tool.parameters_json_schema)
    return tool if schema is None else replace(tool, parameters_json_schema=schema)
