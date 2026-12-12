"""Both places pydantic-ai asks a model for a response are paced.

A turn with a stream handler — every interactive run — reaches the model
through `request_stream()`, and a run without one through `request()`. Covering
only the streamed entry would leave the other unpaced, which is the same
undercount this wrapper exists to remove.
"""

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
