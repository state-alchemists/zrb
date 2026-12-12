"""The WebSearch tool and search-backend result normalizers."""

from typing import Annotated

from pydantic import Field

from zrb.config.config import CFG
from zrb.llm.capabilities.permission import Capability, tag
from zrb.llm.capabilities.tool.purpose import Purpose, requires_purpose
from zrb.llm.capabilities.tool.web.runtime import (
    TIMEOUT_MARGIN_SECONDS,
    notify,
    run_blocking,
)


@requires_purpose
async def search_internet(
    query: Annotated[str, Field(description="Search query.")],
    page: Annotated[int, Field(description="1-indexed results page.")] = 1,
    purpose: Purpose = "",
) -> dict:
    """
    Searches the internet for current facts, docs or news the codebase cannot
    answer. Returns {query, results: [{title, url, snippet, source}], total,
    page, error}.

    Pass keywords, not a sentence, and go past page 1 only when the first page
    has no useful hit. It returns snippets, not pages: WebFetch the URL worth
    reading. A zero-hit answer is evidence about the query, not the web — say
    what you searched.
    """
    notify(f"🔎 Searching ({CFG.SEARCH_INTERNET_METHOD.strip().lower()}): {query!r}...")
    backend = _select_search_backend()
    backend_search = _get_search_backend_function(backend)
    # Every backend is synchronous `requests.get`; run off-loop so a stalled
    # connection cannot block the event loop for sub-agents or the TUI.
    search_timeout = CFG.LLM_WEB_HTTP_TIMEOUT / 1000 + TIMEOUT_MARGIN_SECONDS
    try:
        raw = await run_blocking(backend_search, query, page, timeout=search_timeout)
    except Exception as e:  # noqa: BLE001
        return _create_search_payload(query, [], page, error=str(e))
    return normalize_search_result(raw, backend, page=page)


def normalize_search_result(raw: dict, backend: str, page: int = 1) -> dict:
    """Normalize search results from any backend into a consistent schema."""
    if "error" in raw:
        return raw
    query = raw.get("query", "")
    if backend == "brave":
        return _normalize_brave_result(raw, query, page)
    if backend == "serpapi":
        return _normalize_serpapi_result(raw, query, page)
    if backend == "searxng":
        return _normalize_searxng_result(raw, query)
    if backend == "google_rss":
        return _normalize_google_rss_result(raw, query)
    return raw


def _select_search_backend() -> str:
    """Return the configured backend; keyed backends fall back to Google News RSS."""
    method = CFG.SEARCH_INTERNET_METHOD.strip().lower()
    if method == "serpapi" and CFG.SERPAPI_KEY:
        return "serpapi"
    if method == "brave" and CFG.BRAVE_API_KEY:
        return "brave"
    if method == "searxng":
        return "searxng"
    return "google_rss"


def _get_search_backend_function(backend: str):
    """Import and return the search function for *backend*."""
    # lazy: tests patch `zrb.llm.capabilities.tool.web.search.<backend>.search_internet` at
    # the source path; hoisting would bind the names at load and bypass it.
    if backend == "serpapi":
        from zrb.llm.capabilities.tool.web.search.serpapi import (
            search_internet as backend_search,
        )
    elif backend == "brave":
        from zrb.llm.capabilities.tool.web.search.brave import (
            search_internet as backend_search,
        )
    elif backend == "searxng":
        from zrb.llm.capabilities.tool.web.search.searxng import (
            search_internet as backend_search,
        )
    else:
        from zrb.llm.capabilities.tool.web.search.google_rss import (
            search_internet as backend_search,
        )
    return backend_search


def _normalize_brave_result(raw: dict, query: str, page: int = 1) -> dict:
    web_results = raw.get("web", {}).get("results", [])
    results = []
    for item in web_results[:10]:
        extra = item.get("extra_snippets") or []
        results.append(
            {
                "title": item.get("title", ""),
                "url": item.get("url", ""),
                "snippet": item.get("description", "") or (extra[0] if extra else ""),
                "source": "brave",
            }
        )
    return _create_search_payload(query, results, page)


def _normalize_serpapi_result(raw: dict, query: str, page: int = 1) -> dict:
    query = query or raw.get("search_parameters", {}).get("q", "")
    organic = raw.get("organic_results", [])
    results = []
    for item in organic[:10]:
        results.append(
            {
                "title": item.get("title", ""),
                "url": item.get("link", ""),
                "snippet": item.get("snippet", ""),
                "source": "serpapi",
            }
        )
    return _create_search_payload(query, results, page)


def _normalize_searxng_result(raw: dict, query: str) -> dict:
    results = []
    for item in raw.get("results", [])[:10]:
        results.append(
            {
                "title": item.get("title", ""),
                "url": item.get("url", ""),
                "snippet": item.get("content", ""),
                "source": "searxng",
            }
        )
    return _create_search_payload(query, results, raw.get("pageno", 1))


def _normalize_google_rss_result(raw: dict, query: str) -> dict:
    results = []
    for item in raw.get("results", [])[:10]:
        results.append(
            {
                "title": item.get("title", ""),
                "url": item.get("url", ""),
                "snippet": item.get("snippet", ""),
                "source": item.get("source", "google_rss"),
            }
        )
    return _create_search_payload(query, results, raw.get("page", 1))


def _create_search_payload(
    query: str, results: list[dict], page: int, error: str | None = None
) -> dict:
    return {
        "query": query,
        "results": results,
        "total": len(results),
        "page": page,
        "error": error,
    }


search_internet.__name__ = "WebSearch"
tag(search_internet, Capability.NETWORK)
