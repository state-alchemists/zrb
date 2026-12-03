"""Force the answer tool, so a structured reply cannot be written as prose.

A structured reply is an output tool call: pydantic-ai offers ``final_result``
and reads the answer's fields from the call. Until something forces it, the
model may answer in prose instead — a perfectly good chat reply, and no field
of the shape — so the turn spends its output retries re-asking for the same
answer and then fails with the reply lost. Re-asking cannot cure it: the
request is the same one, so the model reaches for the same words again.

``tool_choice`` is where a provider takes that order. A plain list of names is
sent as *required, restricted to these*, so a request naming every tool it
defines plus the output tool leaves the model two ways to act — work, or
answer — and no third. A provider that refuses forcing, and any request whose
caller chose a ``tool_choice`` itself, are left exactly as they were: the retry
budget and ``output_salvage`` stay the floor for them.

Every function tool is named, including one whose schema is still withheld
behind tool search: pydantic-ai drops the withheld names itself, from the
visibility it resolves for the request, and it knows which tools the turn has
already revealed where this hook cannot. Naming a revealed tool that the
resolved visibility calls visible is what keeps the tool the model just
discovered callable; leaving it out forces the answer instead of the call.

The local tool-search stand-in is named with the rest. A provider that runs
tool search itself replaces that definition before the request, so the name is
dropped and pydantic-ai warns once that it was — the answer tool and every
other tool still carry the force. Telling the two apart here would mean
naming the adapter's native search tool, which the framework does not export,
and a name that is only sometimes sent is the worse of the two.

Imported only where an agent is built: it loads pydantic-ai.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import cast

from pydantic_ai import RunContext
from pydantic_ai.capabilities.abstract import AbstractCapability
from pydantic_ai.models import ModelRequestContext, ModelRequestParameters
from pydantic_ai.models.wrapper import WrapperModel
from pydantic_ai.settings import ModelSettings

TOOL_CHOICE_SETTING = "tool_choice"
"""The ``ModelSettings`` key a provider reads its forced tool from."""

THINKING_SETTING = "thinking"
"""The ``ModelSettings`` key that asks a request to reason before it answers."""

BEDROCK_CONVERSE_MODEL_CLASS = "BedrockConverseModel"
"""The Bedrock adapter that keeps its own switch: its module pulls botocore.

Read by class name for that reason. The Mantle adapters beside it speak the
OpenAI protocol and carry the ordinary flags, so they are not this one.
"""

BEDROCK_FORCING_SWITCH = "bedrock_supports_tool_choice"
"""Bedrock's switch, off for any model whose profile does not turn it on."""


class AnswerToolChoice(AbstractCapability[None]):
    """Make the model call the answer tool instead of writing prose."""

    async def before_model_request(
        self, ctx: RunContext[None], request_context: ModelRequestContext
    ) -> ModelRequestContext:
        parameters = request_context.model_request_parameters
        settings: ModelSettings = cast(
            "ModelSettings", dict(request_context.model_settings or {})
        )
        choice = forced_answer_choice(
            parameters, request_context.model_settings, request_context.model
        )
        if choice is not None:
            request_context.model_settings = {
                **settings,
                TOOL_CHOICE_SETTING: choice,
            }
            return request_context
        if _is_stale_choice(settings.get(TOOL_CHOICE_SETTING), parameters):
            # Set for an earlier shape of this step, when there was an answer
            # tool to name. This request has none, and a name the provider was
            # never sent fails the turn.
            settings.pop(TOOL_CHOICE_SETTING)
            request_context.model_settings = settings
        return request_context


def forced_answer_choice(
    parameters: ModelRequestParameters,
    model_settings: ModelSettings | None,
    model: object,
) -> list[str] | None:
    """The ``tool_choice`` that makes this request answer through its output tool.

    Every tool the request defines, then the output tool: the model may still
    call a tool and carry on working, and it cannot answer without calling the
    one tool that carries the shape.

    ``None`` when there is no output tool to answer through, when the caller
    chose a ``tool_choice`` itself, or when this model's adapter refuses a
    forced one — a request the provider rejects fails the turn outright, which
    is worse than the retry this exists to save.
    """
    if not parameters.output_tools:
        return None
    if (model_settings or {}).get(TOOL_CHOICE_SETTING) is not None:
        return None
    if not _is_forcing_supported(model, model_settings, parameters):
        return None
    return [
        *(tool.name for tool in parameters.function_tools),
        *(tool.name for tool in parameters.output_tools),
    ]


def _underlying(model: object) -> object:
    """The adapter behind whatever wrapper the runner put around the model.

    The runner serves every turn through its own `PacedModel`, so the model a
    hook is handed answers as the wrapper: its profile is the adapter's, but
    the hooks only the adapter overrides — its reading of thinking, its class
    name — are the base ones. Judging the wrapper would force a request the
    adapter beneath it refuses.
    """
    while isinstance(model, WrapperModel):
        model = model.wrapped
    return model


def _profile_of(model: object) -> Mapping[str, object]:
    """The model's capability profile, or an empty one that declares nothing."""
    profile = getattr(_underlying(model), "profile", None)
    return profile if isinstance(profile, Mapping) else {}


def _is_forcing_supported(
    model: object,
    model_settings: ModelSettings | None,
    parameters: ModelRequestParameters,
) -> bool:
    """Whether this model's adapter lets a forced choice be sent for this request.

    Read here rather than left to pydantic-ai, which raises when a model cannot
    honour a forced choice and leaves the turn with nothing to keep. Three
    adapters decide for themselves and each is read as it decides:

    - Bedrock's Converse adapter has its own switch, off unless the profile
      turns it on, and it rejects a forced choice while the request thinks.
    - Every other adapter reads the generic flags, and the two thinking ones
      only apply to a request that thinks: forcing a model that is not
      reasoning costs it nothing.
    """
    profile = _profile_of(model)
    thinks = _is_thinking(model, model_settings, parameters)
    if _is_bedrock_converse(model, profile):
        return profile.get(BEDROCK_FORCING_SWITCH, False) is True and not thinks
    if not profile.get("supports_forced_tool_choice", True):
        return False
    if not thinks:
        return True
    if not profile.get("supports_forced_tool_choice_with_thinking", True):
        return False
    return not profile.get("forced_tool_choice_disables_thinking", False)


def _is_stale_choice(choice: object, parameters: ModelRequestParameters) -> bool:
    """Whether *choice* names an answer tool this request does not have.

    A caller's own list names tools this request carries, so it is left alone;
    one that shares no name with the request was set for another shape of the
    same step and would fail the provider that receives it.
    """
    if not isinstance(choice, list) or parameters.output_tools:
        return False
    known = {tool.name for tool in parameters.function_tools}
    return not (set(choice) & known)


def _is_thinking(
    model: object,
    model_settings: ModelSettings | None,
    parameters: ModelRequestParameters,
) -> bool:
    """Whether this request will reason before it answers.

    Asked of the model where it can answer, because an adapter with a
    provider-specific thinking setting — Anthropic's ``anthropic_thinking``,
    say — knows what the unified key cannot tell, and a force sent against that
    reading is one its adapter rejects. The reading below is the fallback for a
    model whose adapter does not carry the hook, and it says "not thinking"
    where it cannot tell, which is the direction that costs a force rather than
    a turn.
    """
    asked = getattr(_underlying(model), "_request_thinks", None)
    if callable(asked):
        try:
            return bool(asked(model_settings, parameters))
        except TypeError:
            # Another pydantic-ai's signature: fall back rather than fail a turn.
            pass
    profile = _profile_of(model)
    thinking = parameters.thinking
    if thinking is None:
        thinking = (model_settings or {}).get(THINKING_SETTING)
    if thinking is False and not profile.get("thinking_always_enabled", False):
        return False
    if thinking:
        return True
    return bool(
        profile.get("thinking_always_enabled", False)
        or profile.get("thinking_enabled_by_default", False)
    )


def _is_bedrock_converse(model: object, profile: Mapping[str, object]) -> bool:
    """Whether this request is served by Bedrock's Converse adapter.

    Two signals, because a profile cannot be relied on alone: the adapter's own
    class name, and the switch that only its profiles carry — a Converse
    profile may declare no switch at all, as DeepSeek R1's does on Bedrock.
    """
    if type(_underlying(model)).__name__ == BEDROCK_CONVERSE_MODEL_CLASS:
        return True
    return BEDROCK_FORCING_SWITCH in profile
