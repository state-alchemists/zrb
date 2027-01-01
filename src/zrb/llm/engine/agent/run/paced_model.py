"""Pace the run's model requests, one budget entry per request.

`LLM_MAX_REQUEST_PER_MINUTE` is documented as "Max API requests per minute",
and a request is one round: a turn whose tool call makes the model answer
again spends a second one inside the same `agent.run()`. Pacing the turn once,
from the history prepared before its first request, leaves every round after it
unrecorded, so a tool-heavy turn undershoots the budget by its number of rounds
— the 429 this limiter exists to prevent. `PacedModel` waits where the requests
are made: pydantic-ai asks the model for one response per round, through
`request()` or `request_stream()`, and either one spends one entry.

The size paced is the request itself. The turn's first one is credited with
the size `_prepare_history` already measured while fitting — re-walking a
history the fit has just counted buys nothing — and every later request counts
the messages it is about to send, which is the number that changed. A request
with no prompt text is paced like any other: what the budget counts is the
request, not the words in it.

Imported only by a run that has a model to pace: it loads pydantic-ai.
"""

from __future__ import annotations

import sys
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager

from pydantic_ai import RunContext
from pydantic_ai.messages import ModelMessage, ModelResponse
from pydantic_ai.models import Model, ModelRequestParameters, StreamedResponse
from pydantic_ai.models.wrapper import WrapperModel
from pydantic_ai.settings import ModelSettings

from zrb.llm.contracts.config.limiter import LLMLimiter
from zrb.llm.engine.agent.run.sdk_retry_notice import watch_sdk_retries


class PacedModel(WrapperModel):
    """The wrapped model, with every request waiting on the run's per-minute budget.

    One instance belongs to one run: it holds the run's limiter, the print
    function its throttling notice and the SDK's retries are drawn with
    (`sdk_retry_notice`), and the size the turn's fit measured for the request
    about to be sent.
    """

    def __init__(
        self,
        wrapped: Model,
        limiter: LLMLimiter,
        print_fn: Callable[..., object],
        estimated_tokens: int = 0,
    ) -> None:
        super().__init__(wrapped)
        self._limiter = limiter
        self._print_fn = print_fn
        self._notify = throttle_notifier(print_fn)
        # Spent by the turn's first request, which is the one the fit measured.
        self._estimated_tokens = estimated_tokens

    async def request(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> ModelResponse:
        await self._pace(messages)
        with watch_sdk_retries(self._print_fn):
            return await super().request(
                messages, model_settings, model_request_parameters
            )

    @asynccontextmanager
    async def request_stream(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
        run_context: RunContext[object] | None = None,
    ) -> AsyncGenerator[StreamedResponse]:
        """Pace a streamed request; this is the entry a run with a stream handler takes."""
        await self._pace(messages)
        # The SDK retries while the stream opens, before its first event.
        # Exit `watch_sdk_retries` before yielding so closing or cancelling the
        # generator from another `contextvars.Context` never raises ValueError.
        stream_cm = super().request_stream(
            messages, model_settings, model_request_parameters, run_context
        )
        # The SDK retries while the stream opens *and* after it starts emitting.
        # `watch_sdk_retries` restores its own context variable defensively, so the
        # lease can span the body even when this generator is closed from another
        # context.
        with watch_sdk_retries(self._print_fn):
            response_stream = await stream_cm.__aenter__()
            try:
                yield response_stream
            except BaseException:
                if not await stream_cm.__aexit__(*sys.exc_info()):
                    raise
            else:
                await stream_cm.__aexit__(None, None, None)

    async def _pace(self, messages: list[ModelMessage]) -> None:
        """Wait until one more request fits the budget, and record it."""
        # Read and cleared in one step: only the request the fit measured may
        # use its number, or a round's own size would be reported for a turn.
        measured, self._estimated_tokens = self._estimated_tokens, 0
        await self._limiter.acquire(
            messages,
            notifier=self._notify,
            estimated_tokens=measured if measured > 0 else None,
        )


def throttle_notifier(print_fn: Callable[..., object]) -> Callable[[str], None]:
    """A notifier that draws the throttling notice in place, on one line.

    The limiter announces a wait repeatedly and then clears it with an empty
    message, so each one redraws the same line instead of scrolling a new one
    per check. A print function that takes no `end` still works: it is called
    without one.
    """

    def notify(msg: str) -> None:
        if not msg:
            try:
                print_fn("\r\033[K", end="")
            except TypeError:
                pass
            return
        try:
            print_fn(f"\r{msg}", end="")
        except TypeError:
            print_fn(msg)

    return notify
