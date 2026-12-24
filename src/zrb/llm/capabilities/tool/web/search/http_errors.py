"""Shared HTTP helpers for the web tools and internet-search backends."""

from typing import NoReturn

import requests

BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36"
)


class SearchToolError(RuntimeError):
    """A search backend operation failed (credentials, rate limit, network)."""


def require_api_key(api_key: str, key_label: str) -> str:
    """Return *api_key*, or raise a `[SYSTEM SUGGESTION]`-annotated error when it is empty.

    `key_label` is the key's prose name (e.g. "Brave API key").
    """
    if not api_key:
        raise SearchToolError(
            f"Error: {key_label} not configured. "
            f"[SYSTEM SUGGESTION]: Ask the user to provide their {key_label}. Pass it via the 'api_key' parameter in your next search_internet call."
        )
    return api_key


def raise_http_error(
    response: requests.Response,
    service_name: str,
    docs_url: str,
    key_label: str,
) -> NoReturn:
    """Raise a `[SYSTEM SUGGESTION]`-annotated error for a non-200 search response.

    `key_label` is the key's prose name (e.g. "Brave API key"); `docs_url` is
    where the user can get one.
    """
    error_body = response.text[:500] if response.text else "No error details provided"
    status_code = response.status_code
    if status_code == 401:
        raise SearchToolError(
            f"Error: {service_name} authentication failed (status code: {status_code}). "
            f"Response: {error_body}. "
            f"[SYSTEM SUGGESTION]: The API key is invalid or expired. Ask the user to "
            f"verify their {key_label} at {docs_url} and provide a valid one via the "
            f"'api_key' parameter."
        )
    elif status_code == 429:
        raise SearchToolError(
            f"Error: {service_name} rate limit exceeded (status code: {status_code}). "
            f"Response: {error_body}. "
            f"[SYSTEM SUGGESTION]: You have exceeded your {service_name} plan limits. "
            f"Wait before retrying, or ask the user to upgrade their plan."
        )
    elif 400 <= status_code < 500:
        raise SearchToolError(
            f"Error: {service_name} request failed (status code: {status_code}). "
            f"Response: {error_body}. "
            f"[SYSTEM SUGGESTION]: Check your search parameters. The 'language', "
            f"'safe_search', or 'query' may be invalid. Try simplifying the query or "
            f"using default parameters."
        )
    else:
        raise SearchToolError(
            f"Error: {service_name} server error (status code: {status_code}). "
            f"Response: {error_body}. "
            f"[SYSTEM SUGGESTION]: This is likely a temporary {service_name} server "
            f"issue. Retry the search, or inform the user and try again later."
        )
