"""The ``purpose`` line on ``search_tools``, the one tool pydantic-ai builds.

Every tool zrb builds declares a ``purpose``, and an MCP server's schema is
edited to declare one, but ``search_tools`` belongs to neither: pydantic-ai
emits it for the tools marked ``defer_loading`` and assembles its schema inside
its own ``ToolSearchToolset``, after zrb has wrapped the toolsets it wraps, so
`add_optional_purpose` never sees it. The model, told "Always fill this" by
every other tool, writes the line here too; the framework's validator answers
``extra_forbidden`` and the round is spent again on the same context.

The request is the seam, and a capability is public API. `SearchToolPurpose`
gives the definition the model is handed the same required ``purpose``
`with_declared_purpose` gives an MCP server, then takes the argument out again
before the framework validates it. A provider that runs tool search natively
sends no schema of ours to edit, so its own search tool is left alone.

Imported only where an agent is built: it loads pydantic-ai.
"""

from __future__ import annotations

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


class SearchToolPurpose(AbstractCapability[None]):
    """Give ``search_tools`` the ``purpose`` line every other tool asks for."""

    async def before_model_request(
        self, ctx: RunContext[None], request_context: ModelRequestContext
    ) -> ModelRequestContext:
        parameters = request_context.model_request_parameters
        parameters.function_tools = [
            _with_search_purpose(tool) for tool in parameters.function_tools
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


def _with_search_purpose(tool: ToolDefinition) -> ToolDefinition:
    """*tool* asking for ``purpose``, when it is the framework's search tool."""
    if tool.name != SEARCH_TOOLS_NAME:
        return tool
    schema = with_declared_purpose(tool.parameters_json_schema)
    return tool if schema is None else replace(tool, parameters_json_schema=schema)
