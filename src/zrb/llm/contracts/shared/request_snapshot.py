"""Record a turn's last model request, so a side agent reads it from the provider's cache.

A provider caches the leading bytes of a request: system prompt, then tool
definitions, then messages (ADR-0042). A hook or the summarizer that rebuilds the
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
    TextPart,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.models import Model, ModelRequestContext, ModelRequestParameters
from pydantic_ai.models.wrapper import WrapperModel
from pydantic_ai.settings import ModelSettings
from pydantic_ai.tools import ToolDefinition

from zrb.config.config import CFG
from zrb.llm.contracts.shared.request_log import prompt_digest
from zrb.llm.contracts.shared.request_log.prefix_change import (
    note_request,
    sign_request,
)
from zrb.llm.contracts.shared.request_shape import (
    MessageShapes,
    describe_shape_change,
    instructions_shape,
    message_shapes,
)
from zrb.llm.contracts.shared.usage_log import (
    current_caller,
    current_component,
    current_conversation_name,
)
from zrb.util.string.name import get_conversation_key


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

    `shapes` is what each message held when it was recorded, as part kinds and
    content lengths rather than text: a fork compares it with the messages it is
    about to send, so a history rewritten in place after the record names the
    message it changed instead of paying for an unexplained cache miss.
    """

    model: Model
    messages: tuple[ModelMessage, ...]
    response: ModelResponse
    model_settings: ModelSettings | None
    parameters: ModelRequestParameters
    answers: tuple[ToolReturnPart, ...] = ()
    shapes: MessageShapes = ()

    @property
    def model_name(self) -> str:
        """The served model's name, the only one a fork can be cached against."""
        return self.model.model_name

    @property
    def conversation(self) -> list[ModelMessage]:
        """The request's messages followed by its response: what a fork continues."""
        return [*self.messages, self.response]


@dataclass(frozen=True)
class ForkPoint:
    """What a fork sends before the side agent's own messages.

    `messages` is the conversation the fork replays. The recorded request sent
    its leading messages, so a cache serves them at cache price and only what
    follows them is paid for.

    Two shapes reach here. A history that continues a recorded request exactly
    (`continuing`) replays the recorded conversation, with a call's answer when
    the turn left one open. A history that has moved on (`after`) replays itself:
    the recorded conversation is its prefix and the rest is what happened since,
    so the summary describes the history as it stands rather than as it stood
    when the request was sent.
    """

    snapshot: RequestSnapshot
    messages: tuple[ModelMessage, ...]

    @property
    def shared(self) -> int:
        """How many leading messages the recorded request sent, and a cache holds.

        The recorded response is not among them: the model wrote it and no
        request carried it, so the bytes a provider holds stop where the request
        stopped.
        """
        return len(self.snapshot.messages)

    @classmethod
    def continuing(cls, snapshot: RequestSnapshot) -> "ForkPoint":
        """The point that replays the recorded conversation."""
        return cls(snapshot=snapshot, messages=tuple(snapshot.conversation))

    @classmethod
    def after(
        cls, snapshot: RequestSnapshot, messages: Sequence[ModelMessage]
    ) -> "ForkPoint":
        """The point that replays a history beginning with the recorded conversation."""
        return cls(snapshot=snapshot, messages=tuple(messages))

    @property
    def is_exact_continuation(self) -> bool:
        """Whether what this replays is the recorded conversation, whole."""
        return self.messages == tuple(self.snapshot.conversation)

    def head(self) -> list[ModelMessage]:
        """The messages to send before the side agent's own."""
        if not self.is_exact_continuation:
            return list(self.messages)
        return [*self.messages, *_answer_open_calls(self.snapshot)]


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
        self.snapshot = RequestSnapshot(
            model=_unwrapped(request_context.model),
            messages=messages,
            shapes=message_shapes(messages),
            response=response,
            model_settings=request_context.model_settings,
            parameters=request_context.model_request_parameters,
        )
        self.prefix_changes.append(
            _note_prefix_change(
                messages,
                request_context.model_request_parameters,
                _unwrapped(request_context.model).model_name,
            )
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

    def __init__(self, fork: "ForkPoint | RequestSnapshot", reminder: str = "") -> None:
        # A plain snapshot keeps working: it forks the conversation it recorded.
        self._fork = fork if isinstance(fork, ForkPoint) else ForkPoint.continuing(fork)
        self._reminder = reminder
        # The side agent's own output tools, read from the request before the
        # fork replaces its parameters: a name it holds is its own to answer.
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
            *_with_reminder(request_context.messages, self._reminder),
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
        return _answer_in_text(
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


def find_extended_request(messages: Sequence[ModelMessage]) -> "ForkPoint | None":
    """The remembered request whose whole conversation *messages* begins with.

    A compaction at a turn's start sees a history one message past the request it
    wants to continue — the prompt that opened the turn — and `find_request_for`
    refuses it, because a prompt is not a result. This asks what the cache needs
    and the snapshot can answer: does this history begin with everything a
    recorded request sent? A provider matches leading bytes, so that run is read
    at cache price and what the history has added since is paid for.

    The recorded conversation is required whole, not a shared beginning. The
    snapshot lends the fork its instructions, tool definitions and settings, so
    a partial match would lend them to a history that may belong to another
    agent: a history merely opening with the same message as a sub-agent's would
    be summarized under that sub-agent's instructions, and the provider would
    miss the cache anyway. Containment is the identity available here — the same
    run's next turn holds its whole previous conversation, and another run's
    does not.

    The newest request wins a tie. Two requests can hold the same conversation
    with different parameters — a sub-agent and the turn that prompted it — and
    the later one is the bytes the provider saw last, so it is both the snapshot
    whose prefix is most likely still cached and the settings the run last used.

    The fork replays the history itself rather than the recorded conversation, so
    the summary still describes what happened. A history containing no recorded
    conversation whole is not a continuation at all, and `None` comes back: the
    history is quoted as text instead.
    """
    with _remembered_lock:
        candidates = list(reversed(_remembered))
    best: "ForkPoint | None" = None
    for snapshot in candidates:
        conversation = snapshot.conversation
        if _shared_prefix_length(conversation, messages) != len(conversation):
            continue
        if best is None or len(conversation) > len(best.snapshot.conversation):
            best = ForkPoint.after(snapshot, messages)
    return best


def describe_history_divergence(messages: Sequence[ModelMessage]) -> str:
    """Why no remembered request matched *messages*, for the log.

    Names the closest remembered request and how much of it this history still
    begins with, so a request that was recorded but rewritten since reads as a
    partial match instead of one that never existed. Every remembered request is
    measured, not only the newest: sub-agents and hooks record into the same
    registry, and the newest of them may share nothing with this history.
    """
    with _remembered_lock:
        candidates = list(_remembered)
    if not candidates:
        return "no request is recorded in this process"
    measured = [
        (_shared_prefix_length(snapshot.conversation, messages), snapshot)
        for snapshot in candidates
    ]
    shared, closest = max(measured, key=lambda pair: pair[0])
    return (
        f"the closest of {len(candidates)} recorded requests "
        f"({len(closest.conversation)} messages) shares its first {shared} with "
        f"this history ({len(messages)} messages)"
    )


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
        # A message or tool definition this module cannot serialize.
        CFG.LOGGER.debug("Request prefix comparison failed", exc_info=True)
        return None


def _shared_prefix_length(
    conversation: Sequence[ModelMessage], messages: Sequence[ModelMessage]
) -> int:
    """How many leading messages the two hold in common."""
    limit = min(len(conversation), len(messages))
    index = 0
    while index < limit and conversation[index] == messages[index]:
        index += 1
    return index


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


def _answer_in_text(
    response: ModelResponse,
    turn_output_tools: Sequence[ToolDefinition],
    own_output_tools: frozenset[str],
) -> ModelResponse:
    """*response* with calls to the turn's output tool read as the text they carry.

    Only a response made of such calls is rewritten: one that also calls a tool
    the side agent holds is a step toward an answer, and stays as it is. The
    text is the call's string arguments the tool's schema declares free-form,
    in schema order, so a tone enum (`emotion`) is not mistaken for words. A
    call carrying no text leaves the response alone, and the refusal that
    follows names what the side agent may call.
    """
    turn_names = {tool.name: tool for tool in turn_output_tools}
    calls = [part for part in response.parts if isinstance(part, ToolCallPart)]
    if not _is_only_unheld_output_calls(calls, turn_names, own_output_tools):
        return response
    pieces = (_text_arguments(call, turn_names[call.tool_name]) for call in calls)
    text = "\n\n".join(piece for piece in pieces if piece).strip()
    if not text:
        return response
    CFG.LOGGER.info(
        f"The fork called {calls[0].tool_name}, which it does not hold; "
        f"its {len(text)} characters are read as the text reply."
    )
    kept = [part for part in response.parts if not isinstance(part, ToolCallPart)]
    return replace(response, parts=[*kept, TextPart(content=text)])


def _is_only_unheld_output_calls(
    calls: Sequence[ToolCallPart],
    turn_names: dict[str, ToolDefinition],
    own_output_tools: frozenset[str],
) -> bool:
    """Whether *calls* is non-empty and every call is to an output tool the side
    agent does not hold."""
    return bool(calls) and all(
        call.tool_name in turn_names and call.tool_name not in own_output_tools
        for call in calls
    )


def _text_arguments(call: ToolCallPart, definition: ToolDefinition) -> str:
    """The free-form string arguments of *call*, in the order its schema lists them."""
    try:
        arguments = call.args_as_dict()
    except (ValueError, TypeError):
        return ""
    properties = definition.parameters_json_schema.get("properties", {})
    return "\n\n".join(
        value.strip()
        for name, spec in properties.items()
        if isinstance(spec, dict)
        and spec.get("type") == "string"
        and "enum" not in spec
        and isinstance(value := arguments.get(name), str)
        and value.strip()
    )


# What pydantic-ai itself answers an output tool with, so a fork reads the end of
# the turn the way the turn's own history records it.
_OUTPUT_CALL_ANSWER = "Final result processed."
_OPEN_CALL_ANSWER = "Not run: the turn ended before this call's result was read."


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
