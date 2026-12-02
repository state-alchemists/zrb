"""``search_tools`` asks for a ``purpose``, which the framework does not give it.

pydantic-ai builds that tool's schema inside its own toolset, after zrb has
wrapped everything it wraps, so the argument is added at the request boundary
and taken back out before validation. Both halves are checked here: the schema
the model is handed, and a call that carries a line and still runs.
"""

from collections.abc import Callable
from typing import Any

from pydantic_ai import Tool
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


def test_the_search_tool_asks_for_the_line_without_receiving_it():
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

    model = _RecordingModel(respond)
    agent = create_agent(
        model=model, tools=[Tool(hidden, defer_loading=True)], yolo=True
    )

    result = agent.run_sync("go")

    # The run finished, so the line was accepted and dropped before validation:
    # an `extra_forbidden` answer would have spent a round instead.
    assert result.output == "done"
    assert "search_tools" in _called(result.all_messages())
    # Required in the schema the model reads, or it has nothing to obey.
    assert ("search_tools", ["queries", "purpose"]) in model.asked_for[0]
    # A tool that is not the framework's search tool keeps its own schema.
    assert ("hidden", ["x"]) in model.asked_for[0]
