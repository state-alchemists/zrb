"""A retry the provider SDK makes on its own is drawn on the screen.

The OpenAI SDK retried a 408 inside one model request, and the chat showed
"working" for minutes with no word of it. The end-to-end test drives the
installed SDK, so a change to what it logs fails here rather than going quiet.
"""

import contextvars
import logging
from concurrent.futures import ThreadPoolExecutor

import httpx2
import pytest
from openai import AsyncOpenAI

from zrb.llm.engine.agent.run.sdk_retry_notice import (
    create_retry_notice,
    watch_sdk_retries,
)


def _completion_body() -> dict:
    return {
        "id": "x",
        "object": "chat.completion",
        "created": 0,
        "model": "fake",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": "ok"},
                "finish_reason": "stop",
            }
        ],
    }


def _client_answering(*statuses: int) -> AsyncOpenAI:
    """A client whose server answers each status in turn, then 200."""
    remaining = list(statuses)

    def handle(request: httpx2.Request) -> httpx2.Response:
        if remaining:
            # A near-zero delay keeps the test fast; the SDK still retries.
            return httpx2.Response(
                remaining.pop(0), json={}, headers={"retry-after-ms": "1"}
            )
        return httpx2.Response(200, json=_completion_body())

    return AsyncOpenAI(
        api_key="x",
        base_url="http://provider.test/v1",
        max_retries=2,
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(handle)),
    )


async def _ask(client: AsyncOpenAI) -> None:
    await client.chat.completions.create(
        model="fake", messages=[{"role": "user", "content": "ping"}]
    )


@pytest.mark.asyncio
async def test_an_sdk_retry_of_a_408_is_drawn_with_its_status():
    lines: list[str] = []
    with watch_sdk_retries(lines.append):
        await _ask(_client_answering(408))
    assert len(lines) == 1
    assert "Provider request failed (HTTP 408)" in lines[0]
    assert "(retry 1 of 2)" in lines[0]


@pytest.mark.asyncio
async def test_each_retry_gets_its_own_line():
    lines: list[str] = []
    with watch_sdk_retries(lines.append):
        await _ask(_client_answering(502, 408))
    assert ["HTTP 502" in lines[0], "HTTP 408" in lines[1]] == [True, True]
    assert "(retry 2 of 2)" in lines[1]


@pytest.mark.asyncio
async def test_a_request_outside_a_watch_draws_nothing():
    lines: list[str] = []
    await _ask(_client_answering(408))
    with watch_sdk_retries(lines.append):
        pass
    assert lines == []


@pytest.mark.asyncio
async def test_other_handlers_see_no_more_than_before(caplog):
    """Reading the SDK at DEBUG must not hand its DEBUG records to anyone else."""
    caplog.set_level(logging.WARNING)
    with watch_sdk_retries(lambda line: None):
        await _ask(_client_answering(408))
    sdk_records = [r for r in caplog.records if r.name.startswith("openai")]
    assert all(record.levelno >= logging.WARNING for record in sdk_records)


def test_the_anthropic_format_names_the_delay_without_a_reason():
    # anthropic: "Retrying request to %s in %f seconds"
    line = create_retry_notice("", ("/v1/messages", 16.2))
    assert (
        line == "\n[SYSTEM] Provider request failed, the provider SDK retries in 16s..."
    )


@pytest.mark.asyncio
async def test_a_retry_after_a_read_timeout_names_the_timeout():
    calls = {"count": 0}

    def handle(request: httpx2.Request) -> httpx2.Response:
        calls["count"] += 1
        if calls["count"] == 1:
            raise httpx2.ReadTimeout("no answer", request=request)
        return httpx2.Response(200, json=_completion_body())

    client = AsyncOpenAI(
        api_key="x",
        base_url="http://provider.test/v1",
        max_retries=1,
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(handle)),
    )
    lines: list[str] = []
    with watch_sdk_retries(lines.append):
        await _ask(client)
    assert len(lines) == 1
    assert "Timeout" in lines[0]


def test_a_short_backoff_is_not_drawn_as_zero_seconds():
    line = create_retry_notice("HTTP 408", (0.42, 1, 2))
    assert "retries in 0.4s (retry 1 of 2)" in line


def test_the_sdk_logger_level_is_put_back_after_the_last_watch():
    logger = logging.getLogger("openai").getChild("_base_client")
    before = logger.level
    with watch_sdk_retries(lambda line: None):
        with watch_sdk_retries(lambda line: None):
            assert logger.level == logging.DEBUG
        # One request still watched: the logger stays readable.
        assert logger.level == logging.DEBUG
    assert logger.level == before


def test_an_older_sdk_timeout_message_still_names_the_timeout():
    logger = logging.getLogger("openai").getChild("_base_client")
    lines: list[str] = []
    with watch_sdk_retries(lines.append):
        logger.debug("Encountered a timeout exception: %s", "ReadTimeout")
        logger.info("Retrying request in %f seconds (retry %i of %s)", 0.5, 1, 2)
    assert "(ReadTimeout)" in lines[0]


@pytest.mark.asyncio
async def test_a_failing_print_fn_does_not_abort_sdk_retries():
    """A closed UI stream raising in print_fn must never break the SDK's retry loop."""

    def broken_print(_line: str) -> None:
        raise OSError("stream closed")

    with watch_sdk_retries(broken_print):
        await _ask(_client_answering(408))


def test_concurrent_threads_share_sdk_logger_leases_safely():
    logger = logging.getLogger("openai").getChild("_base_client")
    before = logger.level
    filters_before = len(logger.filters)

    def worker(index: int) -> list[str]:
        lines: list[str] = []
        for _ in range(10):
            with watch_sdk_retries(lines.append):
                logger.debug("Encountered an HTTP status error: %i", 500 + index)
                logger.info("Retrying request in %f seconds", 0.5)
        return lines

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(worker, range(8)))

    assert all(len(lines) == 10 for lines in results)
    assert logger.level == before
    assert len(logger.filters) <= filters_before + 1


def test_a_watch_cleaned_up_in_another_context_goes_quiet():
    """A stream closed from elsewhere leaves no watch behind to draw its lines."""
    printed: list[str] = []
    block = watch_sdk_retries(printed.append)
    block.__enter__()
    # The stream is closed by a task that owns a copy of this context, so the
    # token this context set cannot be reset from there.
    contextvars.copy_context().run(block.__exit__, None, None, None)

    logging.getLogger("openai").getChild("_base_client").warning(
        "Retrying request in %f seconds", 1.0
    )

    assert printed == []
