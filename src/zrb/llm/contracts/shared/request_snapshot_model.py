"""The recorded request a fork continues, and the point in a history it resumes from."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.models import Model, ModelRequestParameters
from pydantic_ai.settings import ModelSettings

from zrb.llm.contracts.shared.request_shape import MessageShapes

# What pydantic-ai itself answers an output tool with, so a fork reads the end of
# the turn the way the turn's own history records it.
_OUTPUT_CALL_ANSWER = "Final result processed."
_OPEN_CALL_ANSWER = "Not run: the turn ended before this call's result was read."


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

    @classmethod
    def continuing(cls, snapshot: RequestSnapshot) -> ForkPoint:
        """The point that replays the recorded conversation."""
        return cls(snapshot=snapshot, messages=tuple(snapshot.conversation))

    @classmethod
    def after(
        cls, snapshot: RequestSnapshot, messages: Sequence[ModelMessage]
    ) -> ForkPoint:
        """The point that replays a history beginning with the recorded conversation."""
        return cls(snapshot=snapshot, messages=tuple(messages))

    @property
    def shared(self) -> int:
        """How many leading messages the recorded request sent, and a cache holds.

        The recorded response is not among them: the model wrote it and no
        request carried it, so the bytes a provider holds stop where the request
        stopped.
        """
        return len(self.snapshot.messages)

    @property
    def is_exact_continuation(self) -> bool:
        """Whether what this replays is the recorded conversation, whole."""
        return self.messages == tuple(self.snapshot.conversation)

    def head(self) -> list[ModelMessage]:
        """The messages to send before the side agent's own."""
        if not self.is_exact_continuation:
            return list(self.messages)
        return [*self.messages, *_answer_open_calls(self.snapshot)]


def _answer_open_calls(snapshot: RequestSnapshot) -> list[ModelMessage]:
    """A request answering every tool call in *snapshot*'s response, if any.

    A turn in reply mode ends on an output tool call, and a failed turn may end
    on any call: either leaves a call the side agent's prompt cannot follow. A
    call the history already answered gets that answer, as the tool returned
    it; only a call nothing answered gets a stand-in, so no call is answered
    twice.
    """
    answers = [*snapshot.answers, *_stand_in_answers(snapshot)]
    return [ModelRequest(parts=answers)] if answers else []


def _stand_in_answers(snapshot: RequestSnapshot) -> list[ToolReturnPart]:
    output_names = {tool.name for tool in snapshot.parameters.output_tools}
    answered = {part.tool_call_id for part in snapshot.answers}
    return [
        ToolReturnPart(
            tool_name=call.tool_name,
            content=(
                _OUTPUT_CALL_ANSWER
                if call.tool_name in output_names
                else _OPEN_CALL_ANSWER
            ),
            tool_call_id=call.tool_call_id,
        )
        for call in snapshot.response.parts
        if isinstance(call, ToolCallPart) and call.tool_call_id not in answered
    ]
