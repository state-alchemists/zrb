"""Opening and closing the session's browser, with no Chromium behind the fakes.

The session is driven for real; only the context, the proxy and the driver are
fakes. What these tests pin is the boundary of one launch: the guard goes on the
context before the first page, a launch that cannot take a page releases what it
owns, and a close releases everything even when the browser is already gone.
"""

import sys
import types

import pytest

from zrb.llm.capabilities.tool.web.browser_session import get_browser_profile_dir


class FakePage:
    """What a page action may ask of a page."""

    def __init__(self, url: str = "https://example.com/") -> None:
        self.url = url

    async def title(self) -> str:
        return "Example Domain"


class _PlaywrightError(Exception):
    """What Playwright raises when a page, frame or driver has gone."""


class _FakeContext:
    """A launched context: it records the order of the guard and the first page."""

    def __init__(self) -> None:
        self.events: list[str] = []
        self.pages: list[FakePage] = []
        self.routed: list[str] = []
        self.closed = False

    async def route(self, pattern: str, handler) -> None:
        self.events.append("route")
        self.routed.append(pattern)

    async def new_page(self) -> FakePage:
        self.events.append("new_page")
        page = FakePage()
        self.pages.append(page)
        return page

    async def close(self) -> None:
        self.events.append("close")
        self.closed = True


class _FakeChromium:
    def __init__(self, context: _FakeContext) -> None:
        self._context = context
        self.launch_kwargs: dict | None = None

    async def launch_persistent_context(self, **kwargs):
        self.launch_kwargs = kwargs
        return self._context


class _FakePlaywright:
    def __init__(self, chromium: _FakeChromium) -> None:
        self.chromium = chromium
        self.stopped = False

    async def stop(self) -> None:
        self.stopped = True


class _FakeAsyncPlaywright:
    def __init__(self, playwright: _FakePlaywright) -> None:
        self._playwright = playwright

    async def start(self) -> _FakePlaywright:
        return self._playwright


class _FakeProxy:
    def __init__(self, resolve) -> None:
        self.resolve = resolve
        self.closed = False

    async def start(self) -> int:
        return 12345

    async def close(self) -> None:
        self.closed = True


@pytest.mark.asyncio
async def test_a_launched_browser_guards_the_context_before_the_first_page(monkeypatch):
    """The ownership boundary: one context, guarded first, and every page in it.

    The guard is on the context rather than on a page because a page is not the
    only thing a click can load. Installing it before `new_page` is what makes
    the first request of a popup covered -- there is no ownership question to
    answer later.
    """
    from zrb.llm.capabilities.tool.web import browser_session

    context = _FakeContext()
    chromium = _FakeChromium(context)
    playwright = _FakePlaywright(chromium)
    monkeypatch.setitem(
        sys.modules,
        "playwright.async_api",
        types.SimpleNamespace(
            async_playwright=lambda: _FakeAsyncPlaywright(playwright),
            Error=_PlaywrightError,
        ),
    )
    monkeypatch.setattr(browser_session, "PinnedProxy", _FakeProxy)

    handle = await browser_session.open_browser_page()

    assert context.events == ["route", "new_page"]
    assert context.routed == ["**/*"]
    assert chromium.launch_kwargs is not None
    assert chromium.launch_kwargs["proxy"] == {"server": "http://127.0.0.1:12345"}
    assert chromium.launch_kwargs["user_data_dir"] == str(get_browser_profile_dir())
    assert handle.page is context.pages[0]

    await handle.close()
    assert context.closed is True
    assert playwright.stopped is True


@pytest.mark.asyncio
async def test_a_launch_that_cannot_take_a_page_releases_what_it_owns(monkeypatch):
    """A refused first page is a failed launch, not a leaked proxy and context."""
    from zrb.llm.capabilities.tool.web import browser_session

    class _BrokenContext(_FakeContext):
        async def new_page(self):
            raise _PlaywrightError("the browser closed while opening a tab")

    context = _BrokenContext()
    chromium = _FakeChromium(context)
    playwright = _FakePlaywright(chromium)
    proxy = _FakeProxy(None)
    monkeypatch.setitem(
        sys.modules,
        "playwright.async_api",
        types.SimpleNamespace(
            async_playwright=lambda: _FakeAsyncPlaywright(playwright),
            Error=_PlaywrightError,
        ),
    )
    monkeypatch.setattr(browser_session, "PinnedProxy", lambda resolve: proxy)

    with pytest.raises(browser_session.BrowserUnavailableError):
        await browser_session.open_browser_page()

    assert context.closed is True
    assert proxy.closed is True
    assert playwright.stopped is True


@pytest.mark.asyncio
async def test_a_close_that_fails_still_releases_the_proxy_and_the_driver(monkeypatch):
    """A browser closed under its context must not leave the proxy and driver running."""
    from zrb.llm.capabilities.tool.web import browser_session

    class _GoneContext(_FakeContext):
        async def close(self) -> None:
            self.events.append("close")
            raise _PlaywrightError("Target page, context or browser has been closed")

    context = _GoneContext()
    chromium = _FakeChromium(context)
    playwright = _FakePlaywright(chromium)
    proxy = _FakeProxy(None)
    monkeypatch.setitem(
        sys.modules,
        "playwright.async_api",
        types.SimpleNamespace(
            async_playwright=lambda: _FakeAsyncPlaywright(playwright),
            Error=_PlaywrightError,
        ),
    )
    monkeypatch.setattr(browser_session, "PinnedProxy", lambda resolve: proxy)

    handle = await browser_session.open_browser_page()
    with pytest.raises(_PlaywrightError):
        await handle.close()

    assert proxy.closed is True, "the proxy of a dead browser was left running"
    assert playwright.stopped is True, "the driver of a dead browser was left running"
