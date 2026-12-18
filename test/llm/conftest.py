"""Fixtures shared across the LLM tests.

`openai_endpoint` is an OpenAI-compatible endpoint that answers from a script and
keeps every JSON body it receives: a test that cares what reaches the wire reads
those bodies rather than the agent's messages.
"""

from __future__ import annotations

import json

import httpx
import pytest
from openai import AsyncOpenAI
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.openai import OpenAIProvider


@pytest.fixture
def openai_endpoint():
    """Build a scripted endpoint: an int answer is that HTTP error, a dict a message."""
    return FakeOpenAIEndpoint


@pytest.fixture
def tool_call_answer():
    """An answer that calls one tool, its call id `call_<name>`."""
    return _tool_call


def _completion(message: dict) -> dict:
    return {
        "id": "chatcmpl-1",
        "object": "chat.completion",
        "created": 0,
        "model": "fake",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", **message},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12},
    }


def _stream(message: dict) -> str:
    """The same answer as server-sent events, as a streamed turn receives it."""
    delta = {"role": "assistant", **message}
    if "tool_calls" in delta:
        delta["tool_calls"] = [
            {"index": i, **call} for i, call in enumerate(delta["tool_calls"])
        ]
    chunks = [
        {"choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
        {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
    ]
    lines = [
        "data: "
        + json.dumps(
            {
                "id": "c",
                "object": "chat.completion.chunk",
                "created": 0,
                "model": "fake",
                **chunk,
            }
        )
        for chunk in chunks
    ]
    return "\n\n".join([*lines, "data: [DONE]"]) + "\n\n"


class FakeOpenAIEndpoint:
    """An OpenAI-compatible endpoint that answers from a script and keeps every body."""

    def __init__(self, answers: list[dict | int]) -> None:
        self.answers = list(answers)
        self.bodies: list[dict] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.bodies.append(body)
        answer = self.answers.pop(0)
        if isinstance(answer, int):
            return httpx.Response(answer, json={"error": {"message": "down"}})
        if body.get("stream"):
            return httpx.Response(
                200, text=_stream(answer), headers={"content-type": "text/event-stream"}
            )
        return httpx.Response(200, json=_completion(answer))

    def model(self, name: str = "fake") -> OpenAIChatModel:
        client = AsyncOpenAI(
            base_url="http://fake/v1",
            api_key="test",
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(self)),
        )
        return OpenAIChatModel(name, provider=OpenAIProvider(openai_client=client))


def _tool_call(name: str, arguments: dict) -> dict:
    return {
        "content": None,
        "tool_calls": [
            {
                "id": f"call_{name}",
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(arguments)},
            }
        ],
    }


@pytest.fixture
def forked_summary(monkeypatch):
    """Compact as if a turn had recorded this history's request, with the
    test's own summarizer agent writing the summary.

    The fitting, the archive and the kept tail are then tested without a wire;
    `test/llm/engine/summarizer/test_summary_fork.py` tests the fork itself.
    """
    # lazy: zrb internal (heavy via transitive) — only compaction tests need it.
    from zrb.llm.contracts.config.limiter import llm_limiter
    from zrb.llm.engine.summarizer.history_summarizer import (
        summary_fitting,
        summary_flow,
    )
    from zrb.llm.engine.summarizer.text_summarizer import summarize_short_text

    monkeypatch.setattr(
        summary_flow, "find_compaction_fork", lambda *args, **kwargs: object()
    )

    async def write(fork, agent, spent):
        return await summarize_short_text(
            "Summarize.", agent, llm_limiter, 10**9, spent
        )

    monkeypatch.setattr(summary_fitting, "write_forked_summary", write)
