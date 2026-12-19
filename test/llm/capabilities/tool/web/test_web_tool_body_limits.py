"""WebFetch bounds what it reads: body bytes, read time, and links returned.

The fetch helpers stream a body instead of letting `requests` buffer it whole,
so one huge or endless response cannot exhaust memory or hold the worker. These
tests serve real `requests.Response` objects over an in-memory stream.
"""

import io
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import requests

from zrb.llm.capabilities.tool.web import open_web_page
from zrb.llm.capabilities.tool.web.open_page import (
    MAX_LINKS_ON_PAGE,
    get_page_fallback,
)
from zrb.llm.capabilities.tool.web.url_guard import (
    MAX_WEB_RESPONSE_BYTES,
    get_pinned_web_page_response,
    get_web_page_response,
)

_OVER_CAP = MAX_WEB_RESPONSE_BYTES + 1


class _Stream(io.BytesIO):
    """A raw body that remembers how much of it was read and whether it closed."""

    def __init__(self, size: int) -> None:
        super().__init__(b"x" * size)
        self.consumed = 0

    def read(self, amt=None):
        data = super().read(amt)
        self.consumed += len(data)
        return data

    def stream(self, amt, decode_content=True):
        """What urllib3's response offers `requests` for a streamed body."""
        while chunk := self.read(amt):
            yield chunk


def _response(size: int, headers: dict | None = None) -> requests.Response:
    response = requests.Response()
    response.status_code = 200
    response.url = "https://example.com/page"
    response.headers.update(headers or {})
    response.raw = _Stream(size)
    return response


def _session_serving(*responses: requests.Response) -> MagicMock:
    session = MagicMock()
    session.__enter__.return_value = session
    session.get.side_effect = list(responses)
    return session


def _patch_session(session: MagicMock):
    return patch(
        "zrb.llm.capabilities.tool.web.url_guard.requests.Session",
        return_value=session,
    )


def test_a_small_body_is_readable_from_content():
    response = _response(1000)
    with _patch_session(_session_serving(response)):
        fetched = get_web_page_response("https://example.com/page", "agent")

    assert fetched.content == b"x" * 1000


def test_a_body_over_the_cap_is_refused_without_reading_it_all():
    response = _response(_OVER_CAP * 3)
    with _patch_session(_session_serving(response)):
        with pytest.raises(ValueError, match="byte limit"):
            get_web_page_response("https://example.com/page", "agent")

    assert response.raw.consumed < _OVER_CAP * 3


def test_a_declared_length_over_the_cap_is_refused_before_reading():
    response = _response(10, {"Content-Length": str(_OVER_CAP)})
    with _patch_session(_session_serving(response)):
        with pytest.raises(ValueError, match="byte limit"):
            get_web_page_response("https://example.com/page", "agent")

    assert response.raw.consumed == 0


def test_a_body_that_outlasts_the_deadline_is_refused():
    response = _response(500_000)
    # Start, then every later reading is past the deadline.
    ticks = iter([0.0] + [10_000.0] * 50)
    with (
        _patch_session(_session_serving(response)),
        patch(
            "zrb.llm.capabilities.tool.web.url_guard.time.monotonic",
            side_effect=lambda: next(ticks),
        ),
    ):
        with pytest.raises(requests.exceptions.Timeout):
            get_web_page_response("https://example.com/page", "agent")


def test_a_redirect_is_closed_before_the_next_hop():
    redirect = _response(0, {"Location": "https://example.com/final"})
    redirect.status_code = 302
    final = _response(10)
    with _patch_session(_session_serving(redirect, final)):
        get_web_page_response("https://example.com/start", "agent")

    assert redirect.raw.closed


def test_the_pinned_fetch_bounds_the_body_too():
    response = _response(_OVER_CAP * 2)
    session = MagicMock()
    session.get.return_value = response
    with _patch_session(session):
        with pytest.raises(ValueError, match="byte limit"):
            get_pinned_web_page_response("https://example.com/page", "agent")

    assert response.raw.consumed < _OVER_CAP * 2


def test_links_on_a_page_are_deduplicated_and_capped():
    hrefs = [f"/p{i}" for i in range(MAX_LINKS_ON_PAGE * 2)]
    html = "".join(f'<a href="{h}">x</a><a href="{h}">y</a>' for h in hrefs)
    response = MagicMock(
        url="https://example.com/",
        headers={"Content-Type": "text/html; charset=utf-8"},
        text=html,
    )

    with patch(
        "zrb.llm.capabilities.tool.web.open_page.get_web_page_response",
        return_value=response,
    ):
        _, links, _ = get_page_fallback("https://example.com/", "agent")

    assert len(links) == MAX_LINKS_ON_PAGE
    assert len(set(links)) == MAX_LINKS_ON_PAGE
    assert links[0] == "https://example.com/p0"


@pytest.mark.asyncio
async def test_an_oversized_browser_page_is_refused(browser_path):
    with patch("playwright.async_api.async_playwright") as playwright_ctx:
        mock_p = AsyncMock()
        mock_browser = AsyncMock()
        mock_page = AsyncMock()
        playwright_ctx.return_value.__aenter__.return_value = mock_p
        mock_p.chromium.launch.return_value = mock_browser
        mock_browser.new_page.return_value = mock_page
        mock_response = MagicMock()
        mock_response.headers = {
            "content-type": "text/html",
            "content-length": str(_OVER_CAP),
        }
        mock_page.goto.return_value = mock_response
        mock_page.content.return_value = "<html></html>"
        mock_page.eval_on_selector_all.return_value = []
        # A refused browser page drops to plain HTTP, which bounds its own read.
        with patch(
            "zrb.llm.capabilities.tool.web.open_page.get_page_fallback",
            side_effect=ValueError("Response body exceeds the limit"),
        ) as fallback:
            result = await open_web_page("https://example.com", summarize=False)

    fallback.assert_called_once()
    assert "exceeds" in result["error"]


@pytest.mark.asyncio
async def test_the_browser_loads_through_a_proxy_with_a_download_budget(browser_path):
    """The size check after `goto` cannot stop a chunked body: the proxy the
    browser goes through must cut it while it arrives."""
    from zrb.llm.capabilities.tool.web import open_page

    built: dict[str, object] = {}

    class _Spy:
        download_limit_exceeded = True

        def __init__(self, resolve, max_download_bytes=None):
            built["budget"] = max_download_bytes

        async def start(self):
            raise OSError("stop here")

        async def close(self):
            pass

    with (
        patch.object(open_page, "PinnedProxy", _Spy),
        patch.object(
            open_page, "get_page_fallback", side_effect=ValueError("bounded read")
        ) as fallback,
    ):
        await open_web_page("https://example.com", summarize=False)

    # The cut browser fetch falls back to the bounded plain-HTTP read.
    fallback.assert_called_once()
    assert built["budget"] == MAX_WEB_RESPONSE_BYTES * open_page.BROWSER_BUDGET_FACTOR
