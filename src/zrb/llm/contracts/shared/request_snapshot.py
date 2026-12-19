"""Record a turn's last model request, so a side agent reads it from the provider's cache.

A provider caches the leading bytes of a request: system prompt, then tool
definitions, then messages (ADR-0039). A hook or the summarizer that rebuilds the
conversation as new text — its own system prompt, its own tools, the transcript
quoted — shares none of those bytes with the request the turn just sent, so it
pays full price for a conversation the provider already holds. Measured on
2026-12-18: the same 26k-token history read 99.5% from cache when sent again
with one message appended, 4% with a different tool list, 0% as quoted text.

Two capabilities make the fork:

- `RecordRequest` rides on the turn's own run and keeps the last request it
  sent, with the response that answered it, as a `RequestSnapshot`.
- `ForkRequest` rides on the side agent's run and sends that snapshot's
  messages, instructions, tool definitions and settings verbatim, followed by
  the side agent's own messages. Only the side agent's tools can run: a call to
  any other tool in the list is refused by the agent as an unknown tool, before
  it executes.

Imported only where a request is recorded or forked: it loads pydantic-ai.
"""

from __future__ import annotations

import threading
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass, replace

from pydantic_ai import RunContext
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.models import Model, ModelRequestContext, ModelRequestParameters
from pydantic_ai.models.wrapper import WrapperModel
from pydantic_ai.settings import ModelSettings


@dataclass(frozen=True)
class RequestSnapshot:
    """One model request as it went on the wire, and the response it got.

    `messages` are the request's messages after every history processor and
    request-only rewrite, so a fork resends exactly what the provider cached.
    `parameters` carry the instructions and the tool definitions.

    `answers` are the results a history holds for calls the response made, when
    the turn ran them and ended before sending them (a cancel, a failed next
    request). `find_request_for` fills them in; a fork sends them after the
    response, so the side agent reads what the tools returned.
    """

    model: Model
    messages: tuple[ModelMessage, ...]
    response: ModelResponse
    model_settings: ModelSettings | None
    parameters: ModelRequestParameters
    answers: tuple[ToolReturnPart, ...] = ()

    @property
    def model_name(self) -> str:
        """The served model's name, the only one a fork can be cached against."""
        return self.model.model_name

    @property
    def conversation(self) -> list[ModelMessage]:
        """The request's messages followed by its response: what a fork continues."""
        return [*self.messages, self.response]


class RecordRequest(AbstractCapability[None]):
    """Keep the last request a run sent, for a fork to continue.

    One instance belongs to one run. A request that failed leaves the previous
    snapshot in place: a fork continues the last request that was answered.
    """

    def __init__(self) -> None:
        self.snapshot: RequestSnapshot | None = None

    async def after_model_request(
        self,
        ctx: RunContext[None],
        *,
        request_context: ModelRequestContext,
        response: ModelResponse,
    ) -> ModelResponse:
        self.snapshot = RequestSnapshot(
            model=_unwrapped(request_context.model),
            messages=tuple(request_context.messages),
            response=response,
            model_settings=request_context.model_settings,
            parameters=request_context.model_request_parameters,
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
    """

    def __init__(self, snapshot: RequestSnapshot, reminder: str = "") -> None:
        self._snapshot = snapshot
        self._reminder = reminder

    async def prepare_model_request(
        self,
        ctx: RunContext[None],
        request_context: ModelRequestContext,
    ) -> ModelRequestContext:
        snapshot = self._snapshot
        return replace(
            request_context,
            messages=[
                *snapshot.conversation,
                *_answer_open_calls(snapshot),
                *_with_reminder(request_context.messages, self._reminder),
            ],
            model_settings=snapshot.model_settings,
            model_request_parameters=replace(
                snapshot.parameters, allow_text_output=True
            ),
        )


# What pydantic-ai itself answers an output tool with, so a fork reads the end of
# the turn the way the turn's own history records it.
_OUTPUT_CALL_ANSWER = "Final result processed."
_OPEN_CALL_ANSWER = "Not run: the turn ended before this call's result was read."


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


# Enough for the conversations one process holds at once — a chat, its
# sub-agents, a hook's own run — and small enough that what it keeps alive is a
# handful of requests.
_REMEMBERED_REQUESTS = 8
_remembered: deque[RequestSnapshot] = deque(maxlen=_REMEMBERED_REQUESTS)
_remembered_lock = threading.Lock()


def remember_request(snapshot: RequestSnapshot) -> None:
    """Keep *snapshot* for a side agent that runs after its turn has ended.

    The summarizer compacts at the start of the next turn, when the turn that
    sent the request is gone; it finds the request again by the history it
    continues (`find_request_for`).
    """
    with _remembered_lock:
        _remembered.append(snapshot)


def find_request_for(messages: Sequence[ModelMessage]) -> RequestSnapshot | None:
    """The remembered request whose conversation *messages* continue, or None.

    Matched by value, not by session: a history whose leading messages equal a
    request's messages and its response is that conversation, whoever holds it.
    What may follow is only the results of calls the response made, each call
    answered at most once; the snapshot returned carries them as `answers`. A
    history with anything else after it has moved on, and the newest such
    snapshot does not describe it.
    """
    with _remembered_lock:
        candidates = list(reversed(_remembered))
    for snapshot in candidates:
        conversation = snapshot.conversation
        if len(messages) < len(conversation):
            continue
        answers = _answers_to(snapshot.response, messages[len(conversation) :])
        if answers is not None and list(messages[: len(conversation)]) == list(
            conversation
        ):
            return replace(snapshot, answers=answers) if answers else snapshot
    return None


def describe_history_divergence(messages: Sequence[ModelMessage]) -> str:
    """Why no remembered request matched *messages*, for the log.

    Names the newest remembered request and the first message where the history
    stops equalling it, so a request that was recorded but rewritten since says
    where, instead of reading like one that never existed.
    """
    with _remembered_lock:
        newest = _remembered[-1] if _remembered else None
        recorded = len(_remembered)
    if newest is None:
        return "no request is recorded in this process"
    conversation = newest.conversation
    for index, (sent, held) in enumerate(zip(conversation, messages)):
        if sent != held:
            return (
                f"the newest of {recorded} recorded requests "
                f"({len(conversation)} messages) differs from this history "
                f"({len(messages)} messages) at message {index}: "
                f"{_kinds(sent)} against {_kinds(held)}"
            )
    return (
        f"the newest of {recorded} recorded requests "
        f"({len(conversation)} messages) is not a prefix of this history "
        f"({len(messages)} messages), or it adds more than tool results"
    )


def _kinds(message: ModelMessage) -> str:
    return (
        type(message).__name__
        + "["
        + ",".join(getattr(part, "part_kind", "?") for part in message.parts)
        + "]"
    )


def _with_reminder(messages: list[ModelMessage], reminder: str) -> list[ModelMessage]:
    """*messages* with *reminder* after every refusal of an unknown tool.

    Copies, never edits: the agent's own history keeps pydantic-ai's words.
    """
    if not reminder:
        return messages
    return [
        (
            replace(
                message,
                parts=[_reminded(part, reminder) for part in message.parts],
            )
            if isinstance(message, ModelRequest)
            else message
        )
        for message in messages
    ]


def _reminded(part: object, reminder: str) -> object:
    """*part* with *reminder* appended when it refuses an unknown tool.

    pydantic-ai answers such a call with a retried tool return whose cause is
    `unknown_tool`, before anything runs.
    """
    if (
        isinstance(part, ToolReturnPart)
        and part.retry is not None
        and part.retry.cause == "unknown_tool"
        and isinstance(part.content, str)
    ):
        return replace(part, content=f"{part.content} {reminder}")
    return part


def _answer_open_calls(snapshot: RequestSnapshot) -> list[ModelMessage]:
    """A request answering every tool call in *snapshot*'s response, if any.

    A turn in reply mode ends on an output tool call, and a failed turn may end
    on any call: either leaves a call the side agent's prompt cannot follow. A
    call the history already answered gets that answer, as the tool returned
    it; only a call nothing answered gets a stand-in, so no call is answered
    twice.
    """
    output_names = {tool.name for tool in snapshot.parameters.output_tools}
    answered = {part.tool_call_id for part in snapshot.answers}
    answers = [*snapshot.answers] + [
        ToolReturnPart(
            tool_name=part.tool_name,
            content=(
                _OUTPUT_CALL_ANSWER
                if part.tool_name in output_names
                else _OPEN_CALL_ANSWER
            ),
            tool_call_id=part.tool_call_id,
        )
        for part in snapshot.response.parts
        if isinstance(part, ToolCallPart) and part.tool_call_id not in answered
    ]
    return [ModelRequest(parts=answers)] if answers else []


def _served_name(model: str | Model | None) -> str:
    """The name the provider serves *model* under, or "" for no model."""
    if model is None:
        return ""
    if isinstance(model, str):
        return model.partition(":")[2] or model
    return _unwrapped(model).model_name


def _answers_to(
    response: ModelResponse, rest: Sequence[ModelMessage]
) -> tuple[ToolReturnPart, ...] | None:
    """The tool results in *rest*, or None when *rest* is more than results to
    *response*'s calls, one each."""
    calls = {
        part.tool_call_id for part in response.parts if isinstance(part, ToolCallPart)
    }
    answers: list[ToolReturnPart] = []
    for message in rest:
        if not isinstance(message, ModelRequest):
            return None
        for part in message.parts:
            if not isinstance(part, ToolReturnPart) or part.tool_call_id not in calls:
                return None
            calls.discard(part.tool_call_id)
            answers.append(part)
    return tuple(answers)


def _unwrapped(model: Model) -> Model:
    """The model under any wrappers: a per-run wrapper does not outlive its run."""
    while isinstance(model, WrapperModel):
        model = model.wrapped
    return model
