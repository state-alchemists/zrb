"""The Brave Search backend: one JSON request, and one retry when rate-limited.

Takes its key, safe-search setting and language from `CFG` unless the call passes them,
and refuses any page past the tenth. The shared HTTP error text and browser user agent
live in `http_errors`.
"""

import time

import requests

from zrb.config.config import CFG
from zrb.llm.capabilities.tool.web.search.http_errors import (
    BROWSER_USER_AGENT,
    SearchToolError,
    raise_http_error,
    require_api_key,
)

_SEARCH_URL = "https://api.search.brave.com/res/v1/web/search"
_MAX_PAGE = 10
_MAX_RATE_LIMIT_RETRIES = 1
_DEFAULT_RETRY_AFTER_SECONDS = 1.0


def search_internet(
    query: str,
    page: int = 1,
    safe_search: str = "",
    language: str = "",
    api_key: str = "",
) -> dict[str, object]:
    """
    Searches the web via Brave Search. Use for current information, news, documentation,
    and resources not in the local codebase.
    """
    effective_api_key = require_api_key(api_key or CFG.BRAVE_API_KEY, "Brave API key")
    page = max(1, page)
    if page > _MAX_PAGE:
        raise SearchToolError(
            "Error: Brave Search supports at most 10 result pages. "
            "[SYSTEM SUGGESTION]: Retry with a page number from 1 through 10."
        )
    response = _get_with_rate_limit_retry(
        headers={
            "User-Agent": BROWSER_USER_AGENT,
            "Accept": "application/json",
            "x-subscription-token": effective_api_key,
        },
        params={
            "q": query,
            "count": "10",
            "offset": page - 1,
            "safesearch": safe_search or CFG.BRAVE_API_SAFE,
            "search_lang": language or CFG.BRAVE_API_LANG,
            "summary": "true",
        },
    )
    if response.status_code != 200:
        raise_http_error(
            response,
            service_name="Brave Search",
            docs_url="https://brave.com/search/api/",
            key_label="Brave API key",
        )
    return response.json()


def _get_with_rate_limit_retry(headers: dict, params: dict) -> requests.Response:
    """GET the search URL, retrying a rate-limited answer up to the retry limit."""
    attempt = 0
    while True:
        response = requests.get(
            _SEARCH_URL,
            headers=headers,
            params=params,
            timeout=CFG.LLM_WEB_HTTP_TIMEOUT / 1000,
        )
        if response.status_code != 429 or attempt >= _MAX_RATE_LIMIT_RETRIES:
            return response
        attempt += 1
        time.sleep(_retry_after_seconds(response))


def _retry_after_seconds(response: requests.Response) -> float:
    """Return a safe delay for a Brave rate-limit retry."""
    retry_after = response.headers.get("Retry-After", "")
    try:
        return max(0.0, float(retry_after))
    except (TypeError, ValueError):
        return _DEFAULT_RETRY_AFTER_SECONDS
