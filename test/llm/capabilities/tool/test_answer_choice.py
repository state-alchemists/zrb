"""The answer is forced to be a tool call, so a turn cannot spend its retries on prose.

A structured reply is the output tool's call, and nothing but ``tool_choice``
keeps the model from answering in prose instead. The agent cases check what the
request carries and the answer it still reaches; the ``forced_answer_choice``
cases check the ways a request is deliberately left alone, each of which is a
turn that works today.
"""

import asyncio
from collections.abc import Callable
from typing import Any

import pytest
from pydantic_ai import DeferredToolRequests, Tool
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models import ModelRequestParameters
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.tools import ToolDefinition

from zrb.llm.capabilities.tool.answer_choice import (
    THINKING_SETTING,
    TOOL_CHOICE_SETTING,
    AnswerToolChoice,
    _is_stale_choice,
    forced_answer_choice,
)
from zrb.llm.capabilities.tool.search_purpose import SEARCH_TOOLS_NAME
from zrb.llm.contracts.util.spoken_reply import OUTPUT_TOOL_NAME, SpokenReply
from zrb.llm.engine.agent.common import create_agent

ANSWER = {
    "spoken": "The file has two lines.",
    "body": "`a.txt` holds two lines.",
    "emotion": "neutral",
}


def read_file(path: str) -> str:
    """Read a file from disk."""
    return f"contents of {path}"


def search_files(query: str) -> str:
    """Find files whose name matches a query."""
    return f"matches for {query}"


def hidden(x: int) -> str:
    """A tool the model must search for before it can call."""
    return f"hidden {x}"


class _RecordingModel(FunctionModel):
    """A model that keeps the settings every request is handed."""

    def __init__(self, respond: Callable[..., ModelResponse]) -> None:
        super().__init__(respond)
        self.asked_with: list[Any] = []
        self.asked_allow_text: list[Any] = []

    async def request(
        self,
        messages: list[ModelMessage],
        model_settings: Any,
        model_request_parameters: ModelRequestParameters,
    ) -> ModelResponse:
        self.asked_with.append(model_settings)
        self.asked_allow_text.append(model_request_parameters.allow_text_output)
        return await super().request(messages, model_settings, model_request_parameters)


def _called(messages: list[ModelMessage]) -> list[object]:
    return [
        getattr(part, "tool_name", None)
        for message in messages
        for part in getattr(message, "parts", [])
    ]


def _answer() -> ModelResponse:
    return ModelResponse(parts=[ToolCallPart(OUTPUT_TOOL_NAME, ANSWER)])


def test_every_tool_is_named_beside_the_answer_tool():
    model = _RecordingModel(lambda messages, info: _answer())

    result = create_agent(
        model=model,
        tools=[read_file, search_files],
        output_type=SpokenReply,
        yolo=True,
    ).run_sync("read a.txt")

    assert isinstance(result.output, SpokenReply)
    # The whole list, not only the answer tool: a request naming the answer tool
    # alone would take the model's tools away from it.
    assert set(model.asked_with[0][TOOL_CHOICE_SETTING]) == {
        "read_file",
        "search_files",
        OUTPUT_TOOL_NAME,
    }
    assert len(model.asked_with[0][TOOL_CHOICE_SETTING]) == 3
    # Why that list is the whole fix: text output is allowed on this request, so
    # an unnamed tool_choice resolves to `auto` and the model may answer in
    # prose. Naming every tool is what turns the instruction into `required`.
    assert model.asked_allow_text[0] is True


def test_a_tool_call_still_reaches_the_answer():
    """Forced means one of them, never one of them only."""

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if "read_file" not in _called(messages):
            return ModelResponse(parts=[ToolCallPart("read_file", {"path": "a.txt"})])
        return _answer()

    model = _RecordingModel(respond)

    result = create_agent(
        model=model, tools=[read_file], output_type=SpokenReply, yolo=True
    ).run_sync("read a.txt")

    assert isinstance(result.output, SpokenReply)
    assert result.output.spoken == ANSWER["spoken"]
    assert "read_file" in _called(result.all_messages())
    # Forced on the second request too, or the answer after the work is prose.
    assert all(
        set(settings[TOOL_CHOICE_SETTING]) == {"read_file", OUTPUT_TOOL_NAME}
        for settings in model.asked_with
    )


def test_a_revealed_tool_stays_callable():
    """A tool the search revealed must stay named, or the model cannot call it.

    The hook cannot tell a revealed tool from a still-withheld one — visibility
    is resolved later, by pydantic-ai, which drops the names it finds withheld.
    That is why every function tool is named here, and why this test runs the
    search-then-call flow rather than reading the list.
    """

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if SEARCH_TOOLS_NAME not in _called(messages):
            return ModelResponse(
                parts=[ToolCallPart(SEARCH_TOOLS_NAME, {"queries": ["hidden"]})]
            )
        if "hidden" not in _called(messages):
            return ModelResponse(parts=[ToolCallPart("hidden", {"x": 1})])
        return _answer()

    model = _RecordingModel(respond)

    result = create_agent(
        model=model,
        tools=[Tool(hidden, defer_loading=True)],
        output_type=SpokenReply,
        yolo=True,
    ).run_sync("find and call hidden")

    assert isinstance(result.output, SpokenReply)
    assert "hidden" in _called(result.all_messages())
    # The request after the reveal names it, so the call the model just earned
    # is still one it can make.
    assert "hidden" in model.asked_with[-1][TOOL_CHOICE_SETTING]
    # The tool that reveals it is named on every request.
    for settings in model.asked_with:
        assert SEARCH_TOOLS_NAME in settings[TOOL_CHOICE_SETTING]


def test_a_prose_answer_is_left_alone():
    """``str`` output has no output tool, so forcing would leave no way to answer."""

    model = _RecordingModel(
        lambda messages, info: ModelResponse(parts=[TextPart("an answer")])
    )

    result = create_agent(model=model, tools=[read_file], yolo=True).run_sync(
        "read a.txt"
    )

    assert result.output == "an answer"
    assert TOOL_CHOICE_SETTING not in model.asked_with[0]


def test_the_deferred_approval_path_keeps_the_force():
    """Approval widens the output to a union; the answer tool is still the way out."""

    model = _RecordingModel(lambda messages, info: _answer())

    result = create_agent(
        model=model, tools=[read_file], output_type=SpokenReply
    ).run_sync("read a.txt")

    assert not isinstance(result.output, DeferredToolRequests)
    assert set(model.asked_with[0][TOOL_CHOICE_SETTING]) == {
        "read_file",
        OUTPUT_TOOL_NAME,
    }


def _parameters(
    function_tool_names: list[str],
    output_tool_names: list[str],
    *,
    thinking: bool | None = None,
) -> ModelRequestParameters:
    """Request parameters carrying just what the choice and the guard read."""
    return ModelRequestParameters(
        function_tools=[_definition(name) for name in function_tool_names],
        output_tools=[_definition(name) for name in output_tool_names],
        thinking=thinking,
    )


def _definition(name: str) -> ToolDefinition:
    return ToolDefinition(
        name=name, parameters_json_schema={"type": "object", "properties": {}}
    )


class _StubModel:
    """A model that is only its profile, for the guard to read."""

    def __init__(self, profile: dict[str, object] | None = None) -> None:
        self.profile = profile or {}


class BedrockConverseModel(_StubModel):
    """Bedrock's Converse adapter, which keeps its own forcing switch."""


class BedrockMantleChatModel(_StubModel):
    """Bedrock's OpenAI-protocol adapter, which carries the ordinary flags."""


ANSWER_TOOLS = ["read_file", OUTPUT_TOOL_NAME]


def test_a_callers_own_tool_choice_wins():
    assert (
        forced_answer_choice(
            _parameters(["read_file"], [OUTPUT_TOOL_NAME]),
            {TOOL_CHOICE_SETTING: "auto"},
            _StubModel(),
        )
        is None
    )


def test_a_request_without_an_output_tool_is_left_alone():
    assert (
        forced_answer_choice(_parameters(["read_file"], []), None, _StubModel()) is None
    )


def test_a_model_that_cannot_force_is_left_alone():
    """Not even a request that thinks, because this model never can."""

    for thinking in (None, True):
        assert (
            forced_answer_choice(
                _parameters(["read_file"], [OUTPUT_TOOL_NAME], thinking=thinking),
                None,
                _StubModel({"supports_forced_tool_choice": False}),
            )
            is None
        ), thinking


def test_the_thinking_flags_only_apply_to_a_request_that_thinks():
    """Forcing a model that is not reasoning costs it nothing, so it is allowed."""

    for profile in (
        {"supports_forced_tool_choice_with_thinking": False},
        {"forced_tool_choice_disables_thinking": True},
    ):
        assert (
            forced_answer_choice(
                _parameters(["read_file"], [OUTPUT_TOOL_NAME]),
                None,
                _StubModel(profile),
            )
            == ANSWER_TOOLS
        ), profile
        assert (
            forced_answer_choice(
                _parameters(["read_file"], [OUTPUT_TOOL_NAME], thinking=True),
                None,
                _StubModel(profile),
            )
            is None
        ), profile


def test_the_thinking_setting_is_read_from_the_caller_too():
    profile = {"forced_tool_choice_disables_thinking": True}
    assert (
        forced_answer_choice(
            _parameters(["read_file"], [OUTPUT_TOOL_NAME]),
            {THINKING_SETTING: True},
            _StubModel(profile),
        )
        is None
    )
    # The request's own flag wins over the caller's, as pydantic-ai reads it.
    assert (
        forced_answer_choice(
            _parameters(["read_file"], [OUTPUT_TOOL_NAME], thinking=False),
            {THINKING_SETTING: True},
            _StubModel(profile),
        )
        == ANSWER_TOOLS
    )


def test_a_bedrock_model_is_judged_on_its_own_switch():
    """Bedrock's Converse adapter raises on a forced choice it has not turned on."""

    # A bare profile: the adapter's own class name and the switch's absence.
    assert (
        forced_answer_choice(
            _parameters(["read_file"], [OUTPUT_TOOL_NAME]), None, BedrockConverseModel()
        )
        is None
    )
    assert (
        forced_answer_choice(
            _parameters(["read_file"], [OUTPUT_TOOL_NAME]),
            None,
            _StubModel({"bedrock_supports_tool_choice": False}),
        )
        is None
    )
    switched_on = {"bedrock_supports_tool_choice": True}
    assert (
        forced_answer_choice(
            _parameters(["read_file"], [OUTPUT_TOOL_NAME]),
            None,
            BedrockConverseModel(switched_on),
        )
        == ANSWER_TOOLS
    )
    # It refuses a forced choice while the request thinks, whatever the switch.
    assert (
        forced_answer_choice(
            _parameters(["read_file"], [OUTPUT_TOOL_NAME], thinking=True),
            None,
            BedrockConverseModel(switched_on),
        )
        is None
    )


def test_bedrocks_other_adapter_keeps_the_ordinary_flags():
    """Mantle speaks the OpenAI protocol, so nothing of Converse applies to it."""

    assert (
        forced_answer_choice(
            _parameters(["read_file"], [OUTPUT_TOOL_NAME]),
            None,
            BedrockMantleChatModel(),
        )
        == ANSWER_TOOLS
    )


def test_an_adapters_own_thinking_setting_is_read():
    """Anthropic says what it thinks with `anthropic_thinking`, not `thinking`."""

    anthropic = pytest.importorskip("anthropic")
    from pydantic_ai.models.anthropic import AnthropicModel
    from pydantic_ai.providers.anthropic import AnthropicProvider

    assert anthropic is not None
    model = AnthropicModel("claude-sonnet-4-5", provider=AnthropicProvider(api_key="x"))
    parameters = _parameters(["read_file"], [OUTPUT_TOOL_NAME])
    extended = {"anthropic_thinking": {"type": "enabled", "budget_tokens": 2048}}
    assert forced_answer_choice(parameters, extended, model) is None
    # The same request without thinking keeps the force.
    assert forced_answer_choice(parameters, None, model) == ANSWER_TOOLS


def test_a_wrapped_model_is_judged_as_the_adapter_beneath_it():
    """The runner serves every turn through its own wrapper."""

    pytest.importorskip("anthropic")
    from pydantic_ai.models.anthropic import AnthropicModel
    from pydantic_ai.models.wrapper import WrapperModel
    from pydantic_ai.providers.anthropic import AnthropicProvider

    wrapped = WrapperModel(
        AnthropicModel("claude-sonnet-4-5", provider=AnthropicProvider(api_key="x"))
    )
    parameters = _parameters(["read_file"], [OUTPUT_TOOL_NAME])
    extended = {"anthropic_thinking": {"type": "enabled", "budget_tokens": 2048}}
    assert forced_answer_choice(parameters, extended, wrapped) is None
    assert forced_answer_choice(parameters, None, wrapped) == ANSWER_TOOLS


def test_a_choice_left_for_another_shape_is_dropped():
    """A request with no answer tool cannot name one, even from an earlier one."""

    from pydantic_ai.models import ModelRequestContext

    stale = [OUTPUT_TOOL_NAME]
    without_output = _parameters(["read_file"], [])

    assert _is_stale_choice(stale, without_output) is True
    # A caller's own list names a tool this request carries, so it stays.
    assert _is_stale_choice(["read_file"], without_output) is False
    assert (
        _is_stale_choice(stale, _parameters(["read_file"], [OUTPUT_TOOL_NAME])) is False
    )

    request_context = ModelRequestContext(
        model=_StubModel(),
        messages=[],
        model_settings={TOOL_CHOICE_SETTING: stale},
        model_request_parameters=without_output,
    )
    asyncio.run(AnswerToolChoice().before_model_request(None, request_context))
    assert TOOL_CHOICE_SETTING not in (request_context.model_settings or {})
