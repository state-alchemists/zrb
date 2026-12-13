"""The SearXNG backend, and what to say when no server is running.

Queries `CFG.SEARXNG_BASE_URL` and, on a refused or timed-out connection to the default
localhost URL, names the command that starts one — mentioning Docker when it is
missing. The shared error text and browser user agent live in `http_errors`.
"""

import subprocess

import requests

from zrb.config.config import CFG
from zrb.llm.capabilities.tool.web.search.http_errors import (
    BROWSER_USER_AGENT,
    SearchToolError,
)


def is_docker_installed() -> bool:
    """Check if Docker is installed and accessible."""
    try:
        result = subprocess.run(
            ["docker", "--version"], capture_output=True, text=True, timeout=5
        )
        return result.returncode == 0
    except (subprocess.SubprocessError, FileNotFoundError):
        return False


def is_default_searxng_url(url: str) -> bool:
    """Check if the Searxng URL is the default localhost URL."""
    return url.startswith("http://localhost:") or url.startswith("http://127.0.0.1:")


def search_internet(
    query: str,
    page: int = 1,
    safe_search: int | None = None,
    language: str = "",
) -> dict[str, object]:
    """
    Searches the web via SearXNG (aggregates multiple engines). Use for diverse
    perspectives and public resources.
    """
    if safe_search is None:
        safe_search = CFG.SEARXNG_SAFE
    if not language:
        language = CFG.SEARXNG_LANG

    user_agent = BROWSER_USER_AGENT

    try:
        response = requests.get(
            url=f"{CFG.SEARXNG_BASE_URL.rstrip('/')}/search",
            headers={"User-Agent": user_agent},
            params={
                "q": query,
                "format": "json",
                "pageno": page,
                "safesearch": safe_search,
                "language": language,
            },
            timeout=CFG.LLM_WEB_HTTP_TIMEOUT / 1000,
        )
        if response.status_code != 200:
            error_body = (
                response.text[:500] if response.text else "No error details provided"
            )
            content_type = response.headers.get("Content-Type", "unknown")
            raise SearchToolError(
                f"Error: Unable to retrieve search results from Searxng "
                f"(status code: {response.status_code}, content type: {content_type}). "
                f"Response: {error_body}"
            )
        return response.json()

    except requests.exceptions.ConnectionError as e:
        searxng_url = CFG.SEARXNG_BASE_URL
        is_default_url = is_default_searxng_url(searxng_url)
        docker_installed = is_docker_installed()

        error_msg = (
            f"Error: Unable to connect to Searxng at {searxng_url}. Connection refused."
        )

        if is_default_url and docker_installed:
            root_group = CFG.ROOT_GROUP_NAME
            suggestion = f"[SYSTEM SUGGESTION]: Searxng appears to be not running. You can start it with: {root_group} searxng start"
            error_msg += f"\n\n{suggestion}"

        elif is_default_url and not docker_installed:
            suggestion = "[SYSTEM SUGGESTION]: Searxng is not running and Docker is not installed. Please install Docker first to run Searxng locally."
            error_msg += f"\n\n{suggestion}"

        raise SearchToolError(error_msg) from e

    except requests.exceptions.Timeout as e:
        error_msg = f"Error: Connection to Searxng at {CFG.SEARXNG_BASE_URL} timed out."

        is_default_url = is_default_searxng_url(CFG.SEARXNG_BASE_URL)
        docker_installed = is_docker_installed()

        if is_default_url and docker_installed:
            root_group = CFG.ROOT_GROUP_NAME
            suggestion = f"[SYSTEM SUGGESTION]: Searxng may not be running. You can start it with: {root_group} searxng start"
            error_msg += f"\n\n{suggestion}"

        raise SearchToolError(error_msg) from e
