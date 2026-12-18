"""An unreachable provider is waited out on its own clock, not the transient count."""

import socket
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from zrb.config.config import CFG
from zrb.llm.engine.agent.run.retry_loop import RetryState, handle_stream_error


def _dns_outage():
    """What ollama's gateway answered while ollama.com did not resolve."""
    exc = Exception(
        "status_code: 502, model_name: deepseek-v4.1-flash:cloud, body: Post "
        '"https://ollama.com:443/v1/chat/completions": dial tcp: lookup '
        "ollama.com: no such host"
    )
    exc.status_code = 502
    return exc


@pytest.mark.asyncio
async def test_an_outage_is_retried_past_the_transient_budget():
    state = RetryState(max_transient_retries=2, max_outage_wait=300)
    with patch("asyncio.sleep", new_callable=AsyncMock) as mock_sleep:
        outcomes = [
            await handle_stream_error(
                state, _dns_outage(), ["h"], "hello", [], MagicMock()
            )
            for _ in range(5)
        ]
    assert all(outcome.should_retry for outcome in outcomes)
    assert state.transient_retry_count == 0
    assert [call.args[0] for call in mock_sleep.call_args_list] == [2, 4, 8, 16, 32]


@pytest.mark.asyncio
async def test_an_outage_stops_at_its_clock_and_lands_on_it():
    state = RetryState(max_transient_retries=2, max_outage_wait=10)
    with patch("asyncio.sleep", new_callable=AsyncMock) as mock_sleep:
        retried = []
        for _ in range(5):
            outcome = await handle_stream_error(
                state, _dns_outage(), ["h"], "hello", [], MagicMock()
            )
            retried.append(outcome.should_retry)
    assert retried == [True, True, True, False, False]
    assert sum(call.args[0] for call in mock_sleep.call_args_list) == 10
    assert state.transient_retry_count == 0


@pytest.mark.asyncio
async def test_a_zero_outage_clock_leaves_an_outage_to_the_transient_budget():
    state = RetryState(max_transient_retries=1, max_outage_wait=0)
    with patch("asyncio.sleep", new_callable=AsyncMock):
        first = await handle_stream_error(
            state, _dns_outage(), ["h"], "hello", [], MagicMock()
        )
        second = await handle_stream_error(
            state, _dns_outage(), ["h"], "hello", [], MagicMock()
        )
    assert (first.should_retry, second.should_retry) == (True, False)
    assert state.transient_retry_count == 1


@pytest.mark.asyncio
async def test_a_plain_502_still_spends_the_transient_budget():
    state = RetryState(max_transient_retries=2, max_outage_wait=300)
    exc = Exception("Bad Gateway")
    exc.status_code = 502
    with patch("asyncio.sleep", new_callable=AsyncMock):
        await handle_stream_error(state, exc, ["h"], "hello", [], MagicMock())
    assert state.transient_retry_count == 1
    assert state.outage_waited_seconds == 0


@pytest.mark.asyncio
async def test_a_zero_outage_clock_still_retries_a_raw_dns_failure():
    """A bare resolver error carries no status, and is transient all the same."""
    state = RetryState(max_transient_retries=1, max_outage_wait=0)
    with patch("asyncio.sleep", new_callable=AsyncMock):
        outcome = await handle_stream_error(
            state,
            socket.gaierror(8, "nodename nor servname provided, or not known"),
            ["h"],
            "hello",
            [],
            MagicMock(),
        )
    assert outcome.should_retry is True
    assert state.transient_retry_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("retry_after", [0, None])
async def test_a_zero_wait_still_spends_the_outage_clock(monkeypatch, retry_after):
    """`Retry-After: 0` or `LLM_API_MAX_WAIT=0` must not retry without end."""
    monkeypatch.setattr(CFG, "LLM_API_MAX_WAIT", 0)
    exc = _dns_outage()
    if retry_after is not None:
        exc.retry_after = retry_after
    state = RetryState(max_transient_retries=2, max_outage_wait=3)
    with patch("asyncio.sleep", new_callable=AsyncMock) as mock_sleep:
        retried = []
        for _ in range(6):
            outcome = await handle_stream_error(
                state, exc, ["h"], "hello", [], MagicMock()
            )
            retried.append(outcome.should_retry)
    assert retried == [True, True, True, False, False, False]
    assert [call.args[0] for call in mock_sleep.call_args_list] == [1, 1, 1]
