"""``search_tools`` asks for a ``purpose``, which the framework does not give it.

pydantic-ai builds that tool's schema inside its own toolset, after zrb has
wrapped everything it wraps, so the argument is added at the request boundary
and taken back out before validation. Both halves are checked here, for a call
whose arguments arrive as a dict and for the JSON string a provider streams:
the schema the model is handed, and a call that carries a line and still runs.
"""

import json
from collections.abc import Callable
from typing import Any

import pytest
from pydantic_ai import DeferredToolRequests, Tool
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models import ModelRequestParameters
from pydantic_ai.models.function import AgentInfo, FunctionModel

from zrb.llm.engine.agent.common import create_agent


def hidden(x: int) -> str:
    """A tool the model must search for before it can call."""
    return f"hidden {x}"


def _called(messages: list[ModelMessage]) -> list[object]:
    return [
        getattr(part, "tool_name", None)
        for message in messages
        for part in getattr(message, "parts", [])
    ]


class _RecordingModel(FunctionModel):
    """A model that keeps the tool definitions each request is handed."""

    def __init__(self, respond: Callable[..., Any]) -> None:
        super().__init__(respond)
        self.asked_for: list[list[tuple[str, list[str]]]] = []

    async def request(
        self,
        messages: list[ModelMessage],
        model_settings: Any,
        model_request_parameters: ModelRequestParameters,
    ) -> ModelResponse:
        self.asked_for.append(
            [
                (tool.name, list(tool.parameters_json_schema.get("required", [])))
                for tool in model_request_parameters.function_tools
            ]
        )
        return await super().request(messages, model_settings, model_request_parameters)


@pytest.mark.parametrize("as_json", [False, True])
def test_the_search_tool_asks_for_the_line_without_receiving_it(as_json: bool):
    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        called = _called(messages)
        if "search_tools" not in called:
            args: object = {
                "queries": ["hidden"],
                "purpose": "Finding the tool that hides a value",
            }
            if as_json:
                args = json.dumps(args)
            return ModelResponse(parts=[ToolCallPart("search_tools", args)])
        return ModelResponse(parts=[TextPart("done")])

    model = _RecordingModel(respond)
    agent = create_agent(
        model=model, tools=[Tool(hidden, defer_loading=True)], yolo=True
    )

    result = agent.run_sync("go")

    # The run finished, so the line was accepted and dropped before validation:
    # an `extra_forbidden` answer would have spent a round instead.
    assert result.output == "done"
    search_returns = [
        part.content
        for message in result.all_messages()
        for part in getattr(message, "parts", [])
        if getattr(part, "tool_name", None) == "search_tools"
        and hasattr(part, "content")
    ]
    # The search itself answered with the deferred tool, not with a refusal.
    assert search_returns, "the search never ran"
    assert "hidden" in str(search_returns[0]), search_returns[0]
    # Required in the schema the model reads, or it has nothing to obey.
    assert ("search_tools", ["queries", "purpose"]) in model.asked_for[0]
    # A tool that is not the framework's search tool keeps its own schema.
    assert ("hidden", ["x"]) in model.asked_for[0]


def test_the_search_tool_never_reaches_an_approval_request():
    """The line is dropped before validation, so a deferred approval would lose it.

    pydantic-ai adds `search_tools` outside zrb's approval gate — its
    `ToolSearchToolset` wraps the gated toolset from the outside — so no
    deferred request ever carries one. If a later version gates it, this test
    fails and the strip has to move to execution time, which needs the
    framework's own validator to accept the field.
    """

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        called = _called(messages)
        if "search_tools" not in called:
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        "search_tools",
                        {
                            "queries": ["hidden"],
                            "purpose": "Finding the tool that hides a value",
                        },
                    )
                ]
            )
        return ModelResponse(parts=[TextPart("done")])

    # yolo off: every tool zrb wraps is approval-gated, and an ordinary one
    # comes back as `DeferredToolRequests` in the same setup.
    agent = create_agent(
        model=_RecordingModel(respond), tools=[Tool(hidden, defer_loading=True)]
    )

    result = agent.run_sync("go")

    assert not isinstance(result.output, DeferredToolRequests)
    assert result.output == "done"
