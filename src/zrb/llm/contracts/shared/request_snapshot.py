"""Record a turn's last model request, so a side agent reads it from the provider's cache.

A provider caches the leading bytes of a request: system prompt, then tool
definitions, then messages (ADR-0074). A hook or the summarizer that rebuilds the
conversation as new text — its own system prompt, its own tools, the transcript
quoted — shares none of those bytes with the request the turn just sent, so it
pays full price for a conversation the provider already holds.

Two capabilities make the fork:

- `RecordRequest` rides on the turn's own run and keeps the last request it
  sent, with the response that answered it, as a `RequestSnapshot`.
- `ForkRequest` rides on the side agent's run and sends that snapshot's
  messages, instructions, tool definitions and settings verbatim, followed by
  the side agent's own messages. Only the side agent's tools can run: a call to
  any other tool in the list is refused by the agent as an unknown tool, before
  it executes.

`request_snapshot_model` holds the snapshot, `request_snapshot_registry` the
requests a process remembers, `request_snapshot_fork_reply` the adjustments a
fork makes for a side agent with fewer tools. This module re-exports their public
names and holds the capabilities.

Imported only where a request is recorded or forked: it loads pydantic-ai.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace

from pydantic_ai import RunContext
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.messages import ModelMessage, ModelResponse
from pydantic_ai.models import Model, ModelRequestContext, ModelRequestParameters
from pydantic_ai.models.wrapper import WrapperModel

from zrb.config.config import CFG
from zrb.llm.contracts.shared.request_log import prompt_digest
from zrb.llm.contracts.shared.request_log.prefix_change import (
    note_request,
    sign_request,
)
from zrb.llm.contracts.shared.request_shape import (
    describe_shape_change,
    instructions_shape,
    message_shapes,
)
from zrb.llm.contracts.shared.request_snapshot_fork_reply import (
    read_output_calls_as_text,
    remind_unknown_tool_refusals,
)
from zrb.llm.contracts.shared.request_snapshot_model import ForkPoint, RequestSnapshot
from zrb.llm.contracts.shared.request_snapshot_registry import (
    describe_history_divergence,
    find_extended_request,
    find_request_for,
    remember_request,
)
from zrb.llm.contracts.shared.usage_log import (
    current_caller,
    current_component,
    current_conversation_name,
)
from zrb.util.string.name import get_conversation_key

__all__ = [
    "ForkPoint",
    "ForkRequest",
    "RecordRequest",
    "RequestSnapshot",
    "describe_fork_mismatch",
    "describe_history_divergence",
    "find_extended_request",
    "find_request_for",
    "remember_request",
]


class RecordRequest(AbstractCapability[None]):
    """Keep the last request a run sent, for a fork to continue.

    One instance belongs to one run. A request that failed leaves the previous
    snapshot in place: a fork continues the last request that was answered.

    Each answered request is also compared with the one its conversation sent
    before it (`prefix_change`), in the order they were sent, for the round's
    request rows to carry.
    """

    def __init__(self) -> None:
        self.snapshot: RequestSnapshot | None = None
        self.prefix_changes: list[dict[str, object] | None] = []

    async def after_model_request(
        self,
        ctx: RunContext[None],
        *,
        request_context: ModelRequestContext,
        response: ModelResponse,
    ) -> ModelResponse:
        messages = tuple(request_context.messages)
        parameters = request_context.model_request_parameters
        model = _unwrapped(request_context.model)
        self.snapshot = RequestSnapshot(
            model=model,
            messages=messages,
            shapes=message_shapes(messages),
            response=response,
            model_settings=request_context.model_settings,
            parameters=parameters,
        )
        self.prefix_changes.append(
            _note_prefix_change(messages, parameters, model.model_name)
        )
        return response


class ForkRequest(AbstractCapability[None]):
    """Send a side agent's requests as a continuation of *snapshot*.

    Each attempt's wire request becomes the snapshot's conversation followed by
    the side agent's own messages, under the snapshot's instructions, tool
    definitions and settings. The agent's history is untouched: what it records
    is its own exchange, which is what its result and its usage rows describe.

    A tool call the turn's last response left open is answered before the side
    agent's messages, because a provider refuses a request whose tool call has no
    result. The answer follows the turn's response, so the cached prefix ends
    where it did.

    A text answer is always allowed. The turn may have required a tool call or
    an output tool; the fork answers in prose and leaves `tool_choice` on auto,
    because restricting it makes the provider adapter drop tools from the list
    and the cached prefix with them.

    The turn's whole tool list is on the wire, so the side agent can call a tool
    it does not hold. pydantic-ai refuses the call as an unknown tool before it
    runs and asks again; *reminder* is added to that refusal, so the retry is
    told again which tools it may use and what its one task is.

    The turn's own output tool is the one call a model is most likely to repeat:
    a reply-mode turn ended on it, so the conversation the fork replays shows
    that call as how an answer is given. A side agent that holds no output tool
    has no use for the call, and refusing it three times fails the run (a judge
    that never judged). A response that is nothing but such calls is read as the
    answer it is: the call's text arguments become the side agent's text reply.

    Each attempt logs one line: the request's shape, the digest the turn's own
    row in `request-YYYY-MM.jsonl` would carry, and whether the recorded
    messages changed since they were recorded. A cache miss is then read from
    the line — the fork sent the turn's request, or it did not — instead of
    guessed from the bill.
    """

    def __init__(self, fork: ForkPoint | RequestSnapshot, reminder: str = "") -> None:
        self._fork = fork if isinstance(fork, ForkPoint) else ForkPoint.continuing(fork)
        self._reminder = reminder
        self._own_output_tools: frozenset[str] = frozenset()

    async def prepare_model_request(
        self,
        ctx: RunContext[None],
        request_context: ModelRequestContext,
    ) -> ModelRequestContext:
        fork = self._fork
        snapshot = fork.snapshot
        self._own_output_tools = frozenset(
            tool.name for tool in request_context.model_request_parameters.output_tools
        )
        messages = [
            *fork.head(),
            *remind_unknown_tool_refusals(request_context.messages, self._reminder),
        ]
        parameters = replace(snapshot.parameters, allow_text_output=True)
        CFG.LOGGER.info(_describe_fork(fork, messages, parameters))
        return replace(
            request_context,
            messages=messages,
            model_settings=snapshot.model_settings,
            model_request_parameters=parameters,
        )

    async def after_model_request(
        self,
        ctx: RunContext[None],
        *,
        request_context: ModelRequestContext,
        response: ModelResponse,
    ) -> ModelResponse:
        return read_output_calls_as_text(
            response,
            self._fork.snapshot.parameters.output_tools,
            self._own_output_tools,
        )


def describe_fork_mismatch(
    snapshot: RequestSnapshot | None, model: str | Model | None
) -> str | None:
    """Why *snapshot* cannot be forked for a side agent on *model*, or None.

    *model* None means the side agent has no model of its own and would inherit
    the turn's. A cache belongs to one model, so a side agent configured with
    another one gains nothing from forking and keeps its own request. A model
    given by name is compared without its provider prefix (`ollama:qwen3` serves
    `qwen3`); a name read wrong only costs the fork, never a wrong request.
    """
    if snapshot is None:
        return "no request was recorded for this turn"
    name = _served_name(model)
    if name and name != snapshot.model_name:
        return f"the side agent runs on {name}, the turn on {snapshot.model_name}"
    return None


def _note_prefix_change(
    messages: Sequence[ModelMessage], parameters: ModelRequestParameters, model: str
) -> dict[str, object] | None:
    """What this request changed in its conversation's last one, or `None`.

    The comparison is a diagnosis riding on a request that already succeeded,
    so a part it cannot serialize costs the row its field and nothing else.
    A run with no conversation name — a headless task — has no identity to
    compare under: two unrelated tasks would share the empty name.
    """
    name = current_conversation_name()
    if not name:
        return None
    try:
        # The stable key, as `RequestRecord.session_key` files it: auto-naming
        # renames a conversation after its first turn, and the raw name would
        # make the next request look like the first of a new conversation.
        key = (get_conversation_key(name), current_component(), current_caller())
        return note_request(key, sign_request(messages, parameters, model))
    except (TypeError, ValueError, AttributeError):
        CFG.LOGGER.debug("Request prefix comparison failed", exc_info=True)
        return None


def _describe_fork(
    fork: ForkPoint,
    messages: Sequence[ModelMessage],
    parameters: ModelRequestParameters,
) -> str:
    """The one line a fork writes, so a cache miss is read where it happened.

    It carries the digest `prompt_hash` gives the turn's own messages, which
    joins the line to `request-YYYY-MM.jsonl`: equal digests mean the fork sent
    what the turn sent, and the miss belongs to the provider. Beside it sit the
    shapes the provider prices — instructions, tools, whether a text answer is
    allowed — and whether the recorded request still looks as it did when it was
    recorded. The messages a recorded request sent are the run the provider can
    serve from cache; what follows them is what this call pays for.
    """
    snapshot = fork.snapshot
    line = (
        f"Fork: {len(messages)} messages ({fork.shared} sent by the recorded "
        f"request, {len(messages) - fork.shared} past the cache), "
        f"turn digest {prompt_digest(snapshot.messages)}, "
        f"instructions {instructions_shape(parameters)}, "
        f"function tools {len(parameters.function_tools)}, "
        f"output tools {len(parameters.output_tools)}, "
        f"text answer {'allowed' if parameters.allow_text_output else 'refused'}"
    )
    return f"{line}{describe_shape_change(snapshot.shapes, snapshot.messages)}"


def _served_name(model: str | Model | None) -> str:
    """The name the provider serves *model* under, or "" for no model."""
    if model is None:
        return ""
    if isinstance(model, str):
        return model.partition(":")[2] or model
    return _unwrapped(model).model_name


def _unwrapped(model: Model) -> Model:
    """The model under any wrappers: a per-run wrapper does not outlive its run."""
    while isinstance(model, WrapperModel):
        model = model.wrapped
    return model
