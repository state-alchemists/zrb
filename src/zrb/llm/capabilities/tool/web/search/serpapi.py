"""The SerpApi backend: Google's results through one `serpapi.com` request.

Takes its key, safe-search setting and language from `CFG` unless the call passes them.
A failed request reports only the exception type and the host, because `requests`
writes the prepared URL — the key on it — into its own message. Shared error text and
the browser user agent live in `http_errors`.
"""

import requests

from zrb.config.config import CFG
from zrb.llm.capabilities.tool.web.search.http_errors import (
    BROWSER_USER_AGENT,
    SearchToolError,
    raise_http_error,
)


def search_internet(
    query: str,
    page: int = 1,
    safe_search: str = "",
    language: str = "",
    api_key: str = "",
) -> dict[str, object]:
    """
    Searches the web via SerpApi (Google). Use for high-quality current results —
    documentation, technical articles, and community discussions.
    """
    if not safe_search:
        safe_search = CFG.SERPAPI_SAFE
    if not language:
        language = CFG.SERPAPI_LANG

    effective_api_key = api_key or CFG.SERPAPI_KEY

    if not effective_api_key:
        raise SearchToolError(
            "Error: SerpApi key not configured. "
            "[SYSTEM SUGGESTION]: Ask the user to provide their SerpApi key. Pass it via the 'api_key' parameter in your next search_internet call."
        )

    user_agent = BROWSER_USER_AGENT

    try:
        response = requests.get(
            "https://serpapi.com/search",
            headers={"User-Agent": user_agent},
            params={
                "q": query,
                "start": (page - 1) * 10,
                "hl": language,
                "safe": safe_search,
                "api_key": effective_api_key,
            },
            timeout=CFG.LLM_WEB_HTTP_TIMEOUT / 1000,
        )
    except requests.RequestException as e:
        # `requests` embeds the prepared URL — `api_key` included — in its
        # connection and timeout messages, and this text reaches the model.
        # Name only the exception type and the host, never the URL or query.
        raise SearchToolError(
            f"Error: SerpApi request failed ({type(e).__name__}) for "
            "serpapi.com. [SYSTEM SUGGESTION]: This is likely a transient "
            "network issue. Retry the search, or inform the user and try again "
            "later."
        ) from None
    if response.status_code != 200:
        raise_http_error(
            response,
            service_name="SerpApi",
            docs_url="https://serpapi.com/",
            key_label="SerpApi key",
        )
    return response.json()
