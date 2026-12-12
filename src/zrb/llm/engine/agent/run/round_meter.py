"""Tell the model what its next request costs, once a turn has made a few.

Every request re-sends the whole conversation, so a long turn's input grows with
its round count times its history size. The prompt asks for independent calls in
one response, three tool descriptions repeat it, and `batch_nudge` says it once
per user turn — but a history processor runs before a turn's first round and
never inside the rounds that follow, so the model that has just made its
thirtieth call has never been told what the thirty-first costs. `RoundMeterModel`
sits where the requests are made, beside `PacedModel`, and rides the note on the
request it describes.

The note is not history. It is appended to the outbound messages only, after the
part a provider can cache, so the conversation on disk, what the screen shows and
what the next turn reads are unchanged, and the number is rebuilt from the
conversation rather than remembered.

Imported only by a run that has a model to meter: it loads pydantic-ai.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, Sequence
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import TYPE_CHECKING

from pydantic_ai import RunContext
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    UserPromptPart,
)
from pydantic_ai.models import Model, ModelRequestParameters, StreamedResponse
from pydantic_ai.models.wrapper import WrapperModel
from pydantic_ai.settings import ModelSettings

from zrb.llm.contracts.config.limiter import LLMLimiter, is_turn_start
from zrb.llm.contracts.util.capabilities import model_capabilities

if TYPE_CHECKING:
    from zrb.llm.engine.agent.run.typing_aliases import PromptMessage

METER_MARKER = "[SYSTEM SUGGESTION]: round cost"
"""Opening words of the injected note; a transcript carrying one is recognisable."""

NOTE_RESERVE_TOKENS = 64
"""What the fit reserves for the note, in tokens, on the request that carries one.

The note is one sentence and a number, well inside this ceiling. It is added
after the fit has run, so the fit has to be told one is coming — and
`reserve_note_tokens` says when that is true.
"""


def is_metered(model: "Model | str | None", after_requests: int) -> bool:
    """Whether a run on *model* carries the note at all.

    Zero or less is the switch a user turns off. A model known to malform
    parallel calls is not metered either: the System Context has already
    withdrawn the batch rule for it, and a note pushing the other way would cost
    it both calls in the round. An unrecognised model is treated as able, since
    the deny-list names only models measured to malform.
    """
    if after_requests <= 0:
        return False
    return model_capabilities.get(model).supports_parallel_tool_calls is not False


def reserve_note_tokens(
    history: Sequence[ModelMessage],
    prompt_content: "PromptMessage",
    model: "Model | str | None",
    after_requests: int,
) -> int:
    """What the fit must keep back for the note the next request may carry.

    Only the request that opens a run is fitted; the rounds after it are built
    from tool results, which no fit governs. And the request that opens a turn
    is the turn's first, so it never carries a note. One case is left: a turn
    resumed after an approval, whose first send is a fitted request that is
    already past the threshold. This answers for that case, and for nothing
    else returns zero.
    """
    if prompt_content is not None:
        return 0
    if not is_metered(model, after_requests):
        return 0
    if _requests_so_far(history) < after_requests:
        return 0
    return NOTE_RESERVE_TOKENS


class RoundMeterModel(WrapperModel):
    """The wrapped model, told what the request it is about to answer costs.

    The turn's first *after_requests* requests ride plain; every request after
    them carries the note, because by then the turn has proved it is long rather
    than ordinary. Where the turn has got to is read from the messages each
    request is about to send (`_requests_so_far`) plus the requests this run made
    and got no answer from. Not a counter of its own: a turn suspends for an
    approval and resumes through a second `run_agent`, with a second wrapper, and
    a counter would start that half of the turn over — the longest turns are
    exactly the ones a person had to approve a call in. Reading the conversation
    also survives a retry, which spends a request and leaves no response to
    count.

    Wrapped outside `PacedModel`, so the size paced is the request actually sent,
    the note included.
    """

    def __init__(
        self,
        wrapped: Model,
        limiter: LLMLimiter,
        after_requests: int,
    ) -> None:
        super().__init__(wrapped)
        self._limiter = limiter
        self._after_requests = after_requests
        self._enabled = is_metered(wrapped, after_requests)
        # Requests this run made and got no response from: a retry of the same
        # round spends a request and leaves the conversation unchanged, so the
        # count read from the messages would name it the previous one again.
        self._unanswered = 0

    async def request(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> ModelResponse:
        metered = self._annotate(messages)
        try:
            return await super().request(
                metered, model_settings, model_request_parameters
            )
        except Exception:
            self._unanswered += 1
            raise

    @asynccontextmanager
    async def request_stream(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
        run_context: RunContext[object] | None = None,
    ) -> AsyncGenerator[StreamedResponse]:
        """Meter a streamed request; this is the entry an interactive run takes."""
        metered = self._annotate(messages)
        try:
            async with super().request_stream(
                metered, model_settings, model_request_parameters, run_context
            ) as response_stream:
                yield response_stream
        except Exception:
            self._unanswered += 1
            raise

    def _annotate(self, messages: list[ModelMessage]) -> list[ModelMessage]:
        """*messages* with the note on it when this request has earned one."""
        if not self._enabled:
            return messages
        requests_before = _requests_so_far(messages) + self._unanswered
        if requests_before < self._after_requests:
            return messages
        return _with_note(
            messages,
            _note(requests_before + 1, self._limiter.count_tokens(messages)),
        )


def _requests_so_far(messages: Sequence[ModelMessage]) -> int:
    """How many requests this turn has already made, read from the conversation.

    A response is a request that was answered, and the turn began at the newest
    prompt that was not a tool return (`is_turn_start`). Counting here rather
    than on the wrapper keeps one number across the shapes a turn takes: the
    rounds inside one `agent.run()`, and the half of a turn that resumes through
    a second one after an approval.

    A history with no such prompt anywhere is answered with zero: zrb has no way
    to tell those turns apart from a continuation, and starting the count fresh
    tells the model too little rather than telling it a number that is wrong.
    """
    count = 0
    for message in reversed(messages):
        if is_turn_start(message):
            return count
        if isinstance(message, ModelResponse):
            count += 1
    return 0


def _note(request_number: int, tokens: int) -> str:
    """The note for one request: where the turn has got to, what it costs."""
    return (
        f"{METER_MARKER} — request {request_number} of this turn. It re-sends "
        f"{_about_tokens(tokens)} tokens of conversation, and every further round "
        "re-sends them again. Calls that do not depend on each other belong in "
        "one response."
    )


def _about_tokens(tokens: int) -> str:
    """*tokens* at the precision a reader acts on: `950`, `about 46k`, `about 1.2M`.

    The count is zrb's own, not the provider's, so the note says "about" rather
    than claiming an exactness the number does not have.
    """
    if tokens < 1_000:
        return str(tokens)
    thousands = round(tokens / 1_000)
    if thousands < 1_000:
        return f"about {thousands:,}k"
    return f"about {tokens / 1_000_000:.1f}M"


def _with_note(messages: list[ModelMessage], note: str) -> list[ModelMessage]:
    """*messages* plus *note* as a user prompt, without mutating what was given.

    The note rides on the last request, as one more part of it, rather than as a
    message of its own: two requests in a row are a shape some providers reject,
    and a tool result's request is where the model reads next anyway. Only that
    last message is rebuilt, so the prefix a provider caches stays byte for byte
    what it was. A history that does not end in a request gets a new one.
    """
    part = UserPromptPart(content=note)
    if messages and isinstance(messages[-1], ModelRequest):
        last = messages[-1]
        return [*messages[:-1], replace(last, parts=[*last.parts, part])]
    return [*messages, ModelRequest(parts=[part])]
