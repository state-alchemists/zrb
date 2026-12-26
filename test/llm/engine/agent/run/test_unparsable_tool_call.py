"""A tool call the provider could not parse is retried, not fatal.

The model named a real tool and the call came out malformed this time, so the
same request is sent again: the next sample is usually well formed.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from zrb.llm.engine.agent.run.error_classifier import (
    classify_error_type,
    is_permanent_error,
    is_retryable_error,
    is_unparsable_tool_call_error,
)
from zrb.llm.engine.agent.run.retry_loop import RetryState, handle_stream_error


def test_an_unparsable_tool_call_is_retried():
    """The provider could not parse what the model generated; a resample fixes it.

    It reached gpt-oss on Ollama Cloud mid-stream with no status code, and ended
    the run on the first attempt because nothing here recognised it.
    """
    streamed = Exception(
        "the model returned a tool call that could not be parsed; retry the "
        "request or try a different model"
    )
    assert is_unparsable_tool_call_error(streamed) is True
    assert is_retryable_error(streamed) is True

    local = Exception("error parsing tool call: raw='{\"path\": ', err=EOF")
    local.status_code = 400  # a 500 would be retried on its status alone
    assert is_retryable_error(local) is True

    as_400 = Exception("Bad request")
    as_400.status_code = 400
    as_400.body = {"error": {"message": "failed to parse tool call arguments"}}
    assert is_retryable_error(as_400) is True
    assert is_permanent_error(as_400) is False


def test_a_parse_failure_nested_under_a_generic_message_is_found():
    e = Exception("status_code: 400")
    e.status_code = 400
    e.body = {
        "message": "Bad Request",
        "error": {"message": "failed to parse tool call arguments"},
    }
    assert is_unparsable_tool_call_error(e) is True
    assert is_retryable_error(e) is True


def test_an_unparsable_call_that_exhausts_its_retries_reports_server_error():
    """The request was fine, so the stop hook is not told `invalid_request`."""
    e = Exception("Bad request")
    e.status_code = 400
    e.body = {"error": {"message": "failed to parse tool call arguments"}}
    assert classify_error_type(e) == "server_error"


def test_a_bad_request_is_not_mistaken_for_an_unparsable_call():
    e = Exception("invalid function arguments")
    e.status_code = 400
    assert is_unparsable_tool_call_error(e) is False
    assert is_retryable_error(e) is False


@pytest.mark.asyncio
async def test_an_unparsable_tool_call_sends_the_same_request_again():
    """The history and message are kept as they were: nothing in them was wrong."""
    state = RetryState(transient_retry_count=0, max_transient_retries=2)
    exc = Exception(
        "the model returned a tool call that could not be parsed; retry the "
        "request or try a different model"
    )
    current_history = ["msg1"]

    with patch("asyncio.sleep", new_callable=AsyncMock):
        outcome = await handle_stream_error(
            state, exc, current_history, "hello", [], MagicMock()
        )

    assert outcome.should_retry is True
    assert outcome.new_history == current_history
    assert outcome.new_message == "hello"
    assert state.transient_retry_count == 1
