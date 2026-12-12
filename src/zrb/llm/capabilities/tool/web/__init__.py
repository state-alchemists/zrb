"""The web tools: read a page, search the internet, drive a browser, and the
backends behind them."""

from zrb.llm.capabilities.tool.web.browser_session import (
    BrowserActionError,
    BrowserSession,
    BrowserUnavailableError,
    close_browser_session,
    get_browser_session,
    set_browser_session,
)
from zrb.llm.capabilities.tool.web.browser_tools import (
    capture_browser_screenshot,
    click_browser_target,
    get_browser_snapshot,
    navigate_browser,
    type_browser_text,
)
from zrb.llm.capabilities.tool.web.open_page import (
    convert_html_to_markdown,
    fetch_page_fallback,
    open_web_page,
)
from zrb.llm.capabilities.tool.web.runtime import notify, run_blocking
from zrb.llm.capabilities.tool.web.search_tool import (
    normalize_search_result,
    search_internet,
)

__all__ = [
    "BrowserActionError",
    "BrowserSession",
    "BrowserUnavailableError",
    "capture_browser_screenshot",
    "click_browser_target",
    "close_browser_session",
    "convert_html_to_markdown",
    "fetch_page_fallback",
    "get_browser_session",
    "get_browser_snapshot",
    "navigate_browser",
    "normalize_search_result",
    "notify",
    "open_web_page",
    "run_blocking",
    "search_internet",
    "set_browser_session",
    "type_browser_text",
]
