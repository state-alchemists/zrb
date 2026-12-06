"""The browser session object, driven against a fake connector.

No Chromium here: the session is exercised for real — its thread, its event
loop, launch-once and its close — and only the page behind it is a fake. The
connector is the constructor argument, so nothing reaches into a private name.
"""

import asyncio
import sys
import threading
import types

import pytest

from zrb.llm.capabilities.tool.web.browser_session import (
    BrowserActionError,
    BrowserPageHandle,
    BrowserSession,
    get_browser_profile_dir,
    get_browser_session,
    set_browser_session,
)


class FakePage:
    """What a page action may ask of a page, and a record of what it asked."""

    def __init__(self, url: str = "https://example.com/") -> None:
        self.url = url
        self.calls: list[tuple] = []

    async def title(self) -> str:
        return "Example Domain"


class _PlaywrightError(Exception):
    """What Playwright raises when a page, frame or driver has gone."""


@pytest.fixture
def opened() -> list[FakePage]:
    return []


def _connector(opened: list[FakePage]):
    async def open_page() -> BrowserPageHandle:
        page = FakePage()
        opened.append(page)

        async def close_browser() -> None:
            return None

        return BrowserPageHandle(page, close_browser)

    return open_page


@pytest.fixture
def session(opened):
    """A session whose connector hands back one fake page, and counts launches."""
    closed: list[bool] = []

    async def open_page() -> BrowserPageHandle:
        page = FakePage()
        opened.append(page)

        async def close_browser() -> None:
            closed.append(True)

        return BrowserPageHandle(page, close_browser)

    browser_session = BrowserSession(open_page=open_page)
    yield browser_session
    browser_session.close()
    assert opened, "the connector was never asked for a page"


def test_a_page_action_runs_on_the_sessions_own_loop(session, opened):
    async def read_title(page):
        return {"title": await page.title()}

    assert session.run_page_action(read_title, timeout_seconds=5) == {
        "title": "Example Domain"
    }
    assert session.is_open is True


def test_the_browser_opens_once_and_state_survives_between_calls(session, opened):
    """Cookies, tabs and the current page are the reason the session is kept."""

    async def remember(page):
        page.url = "https://example.com/next"
        return {"url": page.url}

    async def recall(page):
        return {"url": page.url}

    session.run_page_action(remember, timeout_seconds=5)
    assert session.run_page_action(recall, timeout_seconds=5) == {
        "url": "https://example.com/next"
    }
    assert len(opened) == 1


def test_the_browser_lives_on_its_own_thread_not_the_callers(opened):
    """A tool runs on the agent's loop; the browser runs where it was launched."""

    async def where(page):
        return {"on_main_thread": threading.current_thread() is threading.main_thread()}

    result = BrowserSession(open_page=_connector(opened)).run_page_action(
        where, timeout_seconds=5
    )
    assert result == {"on_main_thread": False}


def test_actions_do_not_overlap_on_one_page(opened):
    """Two tool calls must not drive the same page at the same time."""

    order: list[str] = []
    first_started = threading.Event()

    async def action(label):
        order.append(f"{label}-start")
        if label == "a":
            first_started.set()
        await asyncio.sleep(0.2)
        order.append(f"{label}-end")
        return {}

    browser_session = BrowserSession(open_page=_connector(opened))

    def call(label):
        browser_session.run_page_action(lambda page: action(label), timeout_seconds=5)

    first = threading.Thread(target=call, args=("a",))
    first.start()
    assert first_started.wait(5), "the first action never started"
    second = threading.Thread(target=call, args=("b",))
    second.start()
    first.join(5)
    second.join(5)
    browser_session.close()

    assert order == ["a-start", "a-end", "b-start", "b-end"]


def test_a_timed_out_action_is_cancelled_and_the_browser_is_closed(opened):
    """A reply that says "failed" must not leave the click running behind it."""
    started = threading.Event()
    stopped = threading.Event()
    closed: list[bool] = []

    async def hang(page):
        started.set()
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            stopped.set()
            raise
        return {"unreachable": True}

    async def open_page() -> BrowserPageHandle:
        page = FakePage()
        opened.append(page)

        async def close_browser() -> None:
            closed.append(True)

        return BrowserPageHandle(page, close_browser)

    browser_session = BrowserSession(open_page=open_page)
    with pytest.raises(TimeoutError):
        browser_session.run_page_action(hang, timeout_seconds=0.2)

    assert started.wait(5), "the action never ran"
    assert stopped.wait(5), "the timed-out action was left running"
    assert closed == [True], "the browser was left for the next action to find"
    assert browser_session.is_open is False

    async def noop(page):
        return {"ok": True}

    assert browser_session.run_page_action(noop, timeout_seconds=5) == {"ok": True}
    assert len(opened) == 2, "the next action reused the browser it timed out on"
    browser_session.close()


def test_close_lets_go_once_and_a_later_action_opens_again(opened):
    closed: list[bool] = []

    async def open_page() -> BrowserPageHandle:
        page = FakePage()
        opened.append(page)

        async def close_browser() -> None:
            closed.append(True)

        return BrowserPageHandle(page, close_browser)

    browser_session = BrowserSession(open_page=open_page)

    async def noop(page):
        return {}

    browser_session.run_page_action(noop, timeout_seconds=5)
    browser_session.close()
    assert closed == [True]
    assert browser_session.is_open is False
    assert browser_session.run_page_action(noop, timeout_seconds=5) == {}
    assert len(opened) == 2
    browser_session.close()


def test_closing_a_session_that_never_opened_is_harmless():
    BrowserSession(open_page=_connector([])).close()


def test_a_connector_that_fails_is_retried_on_the_next_action(opened):
    attempts: list[int] = []

    async def flaky_open_page() -> BrowserPageHandle:
        attempts.append(1)
        if len(attempts) == 1:
            raise RuntimeError("no browser on this machine")

        async def close_browser() -> None:
            return None

        return BrowserPageHandle(FakePage(), close_browser)

    browser_session = BrowserSession(open_page=flaky_open_page)

    async def noop(page):
        return {"ok": True}

    with pytest.raises(RuntimeError):
        browser_session.run_page_action(noop, timeout_seconds=5)
    assert browser_session.is_open is False
    assert browser_session.run_page_action(noop, timeout_seconds=5) == {"ok": True}
    browser_session.close()


def test_a_driver_error_becomes_a_reported_action_error(opened, monkeypatch):
    """A page that closed mid-action is a sentence, not a raised exception."""
    monkeypatch.setitem(
        sys.modules,
        "playwright.async_api",
        types.SimpleNamespace(Error=_PlaywrightError),
    )
    browser_session = BrowserSession(open_page=_connector(opened))

    async def fail(page):
        raise _PlaywrightError("Target page, context or browser has been closed")

    with pytest.raises(BrowserActionError) as error:
        browser_session.run_page_action(fail, timeout_seconds=5)
    assert "has been closed" in str(error.value)
    browser_session.close()


def test_a_defect_in_the_action_is_not_reported_as_a_browser_failure(opened):
    """`BrowserActionError` is for driver failures; a wrong call still raises."""
    browser_session = BrowserSession(open_page=_connector(opened))

    async def defect(page):
        raise TypeError("a call the page does not accept")

    with pytest.raises(TypeError):
        browser_session.run_page_action(defect, timeout_seconds=5)
    browser_session.close()


def test_the_process_session_is_one_object_until_it_is_replaced():
    first = get_browser_session()
    assert get_browser_session() is first
    set_browser_session(None)
    assert get_browser_session() is not first
    set_browser_session(None)


def test_the_profile_directory_is_the_zrb_one_by_default(monkeypatch):
    from zrb.config.config import CFG

    monkeypatch.setattr(CFG, "LLM_BROWSER_PROFILE_DIR", "")
    assert get_browser_profile_dir().name == "browser-profile"
    assert get_browser_profile_dir().parent.name == ".zrb"
    monkeypatch.setattr(CFG, "LLM_BROWSER_PROFILE_DIR", "~/elsewhere")
    assert get_browser_profile_dir().name == "elsewhere"


@pytest.mark.asyncio
async def test_a_missing_playwright_is_a_sentence_rather_than_a_crash(monkeypatch):
    """A browser nobody installed answers the call, instead of ending it with ImportError."""
    from zrb.llm.capabilities.tool.web import browser_session

    monkeypatch.setitem(sys.modules, "playwright.async_api", None)

    with pytest.raises(browser_session.BrowserUnavailableError) as refusal:
        await browser_session.open_browser_page()

    assert "pip install playwright" in str(refusal.value)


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


def test_the_session_page_handle_keeps_the_page_it_is_given():
    """Switching tabs is a page assignment; the browser stays where it is."""
    page = FakePage()
    handle = BrowserPageHandle(page, _no_close)
    other = FakePage("https://example.com/other")
    handle.page = other
    assert handle.page is other


async def _no_close() -> None:
    pass


class _ClosablePage(FakePage):
    """A page that can be closed the way Playwright's is: by `is_closed`."""

    def __init__(self, url: str = "https://example.com/") -> None:
        super().__init__(url)
        self.closed = False

    def is_closed(self) -> bool:
        return self.closed


def _closable_connector(pages: list[_ClosablePage], closed: list[bool]):
    async def open_page() -> BrowserPageHandle:
        page = _ClosablePage()
        pages.append(page)

        async def close_browser() -> None:
            closed.append(True)

        return BrowserPageHandle(page, close_browser)

    return open_page


def test_a_closed_window_is_replaced_by_a_new_browser():
    """Closing the window is not the end of the session: the next call reopens."""

    pages: list[_ClosablePage] = []
    closed: list[bool] = []
    browser_session = BrowserSession(open_page=_closable_connector(pages, closed))

    async def noop(page):
        return {"url": page.url}

    first = browser_session.run_page_action(noop, timeout_seconds=5)
    pages[0].closed = True
    second = browser_session.run_page_action(noop, timeout_seconds=5)

    assert first == second == {"url": "https://example.com/"}
    assert len(pages) == 2, "the closed page was handed to the next action"
    assert closed == [True], "the dead browser was left for the next action to find"
    browser_session.close()


def test_a_page_that_cannot_say_whether_it_closed_is_kept():
    """A connector need not answer `is_closed`; not knowing must not cost a launch."""

    opened: list[FakePage] = []
    browser_session = BrowserSession(open_page=_connector(opened))

    async def noop(page):
        return {}

    browser_session.run_page_action(noop, timeout_seconds=5)
    browser_session.run_page_action(noop, timeout_seconds=5)
    browser_session.close()

    assert len(opened) == 1


def test_a_page_that_raises_when_asked_counts_as_closed(monkeypatch):
    """The answer is the driver's, and a driver that went away cannot be driven."""

    class _RaisedPage(_ClosablePage):
        def is_closed(self) -> bool:
            raise _PlaywrightError("Target page, context or browser has been closed")

    monkeypatch.setitem(
        sys.modules,
        "playwright.async_api",
        types.SimpleNamespace(Error=_PlaywrightError),
    )
    opened: list[FakePage] = []
    closed: list[bool] = []

    async def open_page() -> BrowserPageHandle:
        page = _RaisedPage()
        opened.append(page)

        async def close_browser() -> None:
            closed.append(True)

        return BrowserPageHandle(page, close_browser)

    browser_session = BrowserSession(open_page=open_page)

    async def noop(page):
        return {}

    browser_session.run_page_action(noop, timeout_seconds=5)
    browser_session.run_page_action(noop, timeout_seconds=5)
    browser_session.close()

    assert len(opened) == 2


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
