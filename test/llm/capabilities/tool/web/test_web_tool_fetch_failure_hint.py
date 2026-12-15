"""A failed fetch is told apart by what the server said."""

from unittest.mock import MagicMock, patch

import pytest
import requests

from zrb.llm.capabilities.tool.web import open_web_page

_FETCHER = "zrb.llm.capabilities.tool.web.open_page.get_pinned_web_page_response"


def _answer(status: int) -> MagicMock:
    """A response whose `raise_for_status` raises as `requests` does."""
    response = MagicMock(status_code=status, url="https://example.com/x")
    response.raise_for_status.side_effect = requests.HTTPError(
        f"{status} Error", response=MagicMock(status_code=status)
    )
    return response


async def _error_when(**fetcher) -> str:
    with patch(_FETCHER, **fetcher):
        result = await open_web_page("https://example.com/x", purpose="read")
    return result["error"]


@pytest.mark.parametrize("status", [400, 403, 404, 410])
@pytest.mark.asyncio
async def test_a_4xx_answer_says_the_url_is_wrong_not_to_retry(status):
    error = await _error_when(return_value=_answer(status))
    assert f"The server answered {status}" in error
    assert "will not change that" in error
    assert "retry once" not in error


@pytest.mark.parametrize("status", [429, 503])
@pytest.mark.asyncio
async def test_a_retryable_answer_still_suggests_one_retry(status):
    assert "retry once" in await _error_when(return_value=_answer(status))


@pytest.mark.asyncio
async def test_a_timeout_still_suggests_one_retry():
    assert "retry once" in await _error_when(side_effect=TimeoutError("timed out"))
