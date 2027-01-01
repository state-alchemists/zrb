"""Both places pydantic-ai asks a model for a response are paced.

A turn with a stream handler — every interactive run — reaches the model
through `request_stream()`, and a run without one through `request()`. Covering
only the streamed entry would leave the other unpaced, which is the same
undercount this wrapper exists to remove.
"""

import asyncio
import contextvars
import logging
from contextlib import asynccontextmanager

import pytest
from pydantic_ai.messages import ModelRequest, UserPromptPart
from pydantic_ai.models import ModelRequestParameters
from pydantic_ai.models.test import TestModel

from zrb.llm.contracts.config.limiter import LLMLimiter
from zrb.llm.engine.agent.run.paced_model import PacedModel, throttle_notifier


class RecordingLimiter(LLMLimiter):
    """A real limiter that keeps what each request was paced at."""

    def __init__(self):
        super().__init__()
        self.pacing_enabled = True
        self.paced: list[int | None] = []

    async def acquire(self, content, notifier=None, estimated_tokens=None):
        self.paced.append(estimated_tokens)
        await super().acquire(
            content, notifier=notifier, estimated_tokens=estimated_tokens
        )


MESSAGES = [ModelRequest(parts=[UserPromptPart(content="ping")])]


@pytest.mark.asyncio
async def test_a_streamed_request_is_paced():
    limiter = RecordingLimiter()
    model = PacedModel(TestModel(), limiter, print)

    async with model.request_stream(MESSAGES, None, ModelRequestParameters()):
        pass

    assert len(limiter.paced) == 1


@pytest.mark.asyncio
async def test_a_request_is_paced():
    limiter = RecordingLimiter()
    model = PacedModel(TestModel(), limiter, print)

    response = await model.request(MESSAGES, None, ModelRequestParameters())

    assert response.parts
    assert len(limiter.paced) == 1


def test_the_throttle_notice_redraws_one_line():
    """The limiter announces every re-check and then clears it: one line, not a scroll."""
    printed: list[tuple[str, object]] = []

    def print_fn(msg, end="\n"):
        printed.append((msg, end))

    notify = throttle_notifier(print_fn)
    notify("Rate Limit reached: Max Requests (60/min). Waiting 1.0s...")
    notify("")

    assert printed == [
        ("\rRate Limit reached: Max Requests (60/min). Waiting 1.0s...", ""),
        ("\r\033[K", ""),
    ]


def test_a_print_function_that_takes_no_end_still_gets_the_notice():
    """A caller's print function is not required to accept `end`."""
    printed: list[str] = []

    notify = throttle_notifier(printed.append)
    notify("Rate Limit reached")
    notify("")

    assert printed == ["Rate Limit reached"]


class _FakeStreamModel(TestModel):
    """A TestModel whose `request_stream` records enter/exit and optional retry log."""

    def __init__(self, *, log_retry: bool = False, suppress_exc: bool = False):
        super().__init__()
        self.log_retry = log_retry
        self.suppress_exc = suppress_exc
        self.entered = False
        self.exited_with: list[type[BaseException] | None] = []

    @asynccontextmanager
    async def request_stream(
        self, messages, model_settings, model_request_parameters, run_context=None
    ):
        if self.log_retry:
            logger = logging.getLogger("openai").getChild("_base_client")
            logger.debug("Encountered an HTTP status error: %i", 408)
            logger.info("Retrying request in %f seconds (retry %i of %s)", 0.5, 1, 2)
        self.entered = True
        try:
            async with super().request_stream(
                messages, model_settings, model_request_parameters, run_context
            ) as stream:
                yield stream
        except BaseException as exc:
            self.exited_with.append(type(exc))
            if not self.suppress_exc:
                raise
        else:
            self.exited_with.append(None)


@pytest.mark.asyncio
async def test_closing_request_stream_from_another_context_does_not_raise():
    """Closing the async generator from another `contextvars.Context` must not
    raise `ValueError` from a `ContextVar` held across `yield`."""
    wrapped = _FakeStreamModel(log_retry=True)
    lines: list[str] = []
    model = PacedModel(wrapped, RecordingLimiter(), lines.append)

    cm = model.request_stream(MESSAGES, None, ModelRequestParameters())
    ctx_open = contextvars.copy_context()
    ctx_close = contextvars.copy_context()

    await asyncio.create_task(cm.__aenter__(), context=ctx_open)
    assert wrapped.entered is True
    assert len(lines) == 1 and "HTTP 408" in lines[0]

    # Closing in a completely different Context must succeed cleanly.
    await asyncio.create_task(cm.__aexit__(None, None, None), context=ctx_close)
    assert wrapped.exited_with == [None]


@pytest.mark.asyncio
async def test_request_stream_forwards_exceptions_to_wrapped_aexit():
    wrapped = _FakeStreamModel(suppress_exc=False)
    model = PacedModel(wrapped, RecordingLimiter(), lambda *_: None)

    with pytest.raises(RuntimeError, match="boom"):
        async with model.request_stream(MESSAGES, None, ModelRequestParameters()):
            raise RuntimeError("boom")

    assert wrapped.exited_with == [RuntimeError]

    suppressing = _FakeStreamModel(suppress_exc=True)
    suppress_model = PacedModel(suppressing, RecordingLimiter(), lambda *_: None)
    async with suppress_model.request_stream(MESSAGES, None, ModelRequestParameters()):
        raise RuntimeError("swallowed")
    assert suppressing.exited_with == [RuntimeError]
