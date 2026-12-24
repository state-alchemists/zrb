"""The agent's own browser: one Playwright session per process, kept between calls.

A browser is expensive to open and worth keeping: the cookies, the signed-in tab
and the page a previous call navigated to are the state the next call builds on.
One session is opened on the first tool call and held until the process exits, on
a thread of its own — a tool call runs on the agent's event loop, and a second
run in the same process would break a browser bound to the first. A window that
was closed under it is not the end of the session: the next call opens a
replacement. An action crosses to that thread through `run_page_action`, which
is synchronous on purpose: a tool awaits it via `run_blocking`, so the agent's
loop stays free.

The browser is a Chromium zrb launches with the persistent profile under
`CFG.LLM_BROWSER_PROFILE_DIR`. Every connection is pinned through the loopback
proxy `WebFetch` uses, and the URL guard is installed on the browser *context*
before the first page exists. That is the whole ownership boundary: the context
is zrb's, so every page in it is zrb's, and a redirect, a subresource, an iframe
or a tab a click opens is guarded without anyone having to decide whether it
belongs to the session.
"""

from __future__ import annotations

import asyncio
import atexit
import concurrent.futures
import threading
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import TYPE_CHECKING, Optional

from zrb.config.config import CFG
from zrb.llm.capabilities.tool.web.pinned_proxy import PinnedProxy
from zrb.llm.capabilities.tool.web.runtime import LOCAL_PROCESSING_TIMEOUT_SECONDS
from zrb.llm.capabilities.tool.web.url_guard import (
    install_request_guard,
    resolve_proxy_addresses,
)

if TYPE_CHECKING:
    from playwright.async_api import BrowserContext, Page, Playwright

# A launch plus a page action can outlast a page load; the loop thread is joined
# on this budget so a wedged browser cannot hold the process open.
_CLOSE_TIMEOUT_SECONDS = 10

PageAction = Callable[["Page"], Awaitable[dict]]

_SESSION: Optional["BrowserSession"] = None


class BrowserUnavailableError(RuntimeError):
    """The browser could not be opened: no Playwright, or no Chromium to launch."""


class BrowserActionError(RuntimeError):
    """A page action failed; the message is what the model should be told."""


def get_browser_profile_dir() -> Path:
    """The directory the agent's own browser keeps its profile in.

    Persistent on purpose: the logins a person makes in that window are what a
    later session reuses, so the path is a setting rather than a temp directory.
    An unset setting means `~/.zrb/browser-profile`.
    """
    configured = CFG.LLM_BROWSER_PROFILE_DIR.strip()
    if configured:
        return Path(configured).expanduser()
    return Path.home() / ".zrb" / "browser-profile"


class BrowserPageHandle:
    """The page a session drives, and how to let go of the browser behind it.

    Built by the connector, so the session never has to know how the browser
    was opened or what closing it takes.
    """

    def __init__(
        self,
        page: "Page",
        close_browser: Callable[[], Awaitable[None]],
    ) -> None:
        """Hold *page*, and call *close_browser* once when the session closes."""
        self._page = page
        self._close_browser = close_browser

    @property
    def page(self) -> "Page":
        """The Playwright page this session drives."""
        return self._page

    @page.setter
    def page(self, page: "Page") -> None:
        """Drive *page* from now on: the tab a click opened becomes the one read."""
        self._page = page

    async def close(self) -> None:
        """Let go of the browser behind this page."""
        await self._close_browser()


class BrowserSession:
    """One browser for the process, opened on first use and kept until exit.

    *open_page* builds the handle; the default is `open_browser_page`, which
    launches Chromium. A test passes a fake connector and drives this object for
    real — thread, loop, launch-once and close included.
    """

    def __init__(
        self,
        open_page: Callable[[], Awaitable[BrowserPageHandle]] = None,  # type: ignore[assignment]
    ) -> None:
        """Build a session that opens its browser through *open_page*."""
        self._open_page = open_page or open_browser_page
        self._handle: BrowserPageHandle | None = None
        self._launch_lock: asyncio.Lock | None = None
        self._action_lock: asyncio.Lock | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._loop_lock = threading.Lock()

    @property
    def is_open(self) -> bool:
        """Whether a browser has been launched and not yet closed."""
        return self._handle is not None

    def set_active_page(self, page: "Page") -> None:
        """Make *page* the one later actions run on.

        The session outlives the page it started on: a click that opens a tab
        creates a page of its own in the same browser, and every tool after that
        click means the new one. The handle keeps the browser, so switching the
        page leaves the tab that opened it open.
        """
        if self._handle is not None:
            self._handle.page = page

    def run_page_action(self, action: PageAction, timeout_seconds: float) -> dict:
        """Run ``await action(page)`` on the session's thread; return what it returned.

        Synchronous by design: a tool wraps this in `run_blocking`, and the agent's
        event loop is never blocked on a browser. *timeout_seconds* bounds the
        whole call, launch included.

        A call that runs out of time is not left to finish into a reply nobody
        reads: it is cancelled, and the browser is closed rather than handed to
        the next action in an unknown state. The next call opens a fresh browser,
        which costs the session state but never races a side effect the caller
        has already reported as failed.
        """
        loop = self._ensure_loop()
        future = asyncio.run_coroutine_threadsafe(self._run_action(action), loop)
        try:
            return future.result(timeout=timeout_seconds)
        except concurrent.futures.TimeoutError:
            future.cancel()
            self._close_after_timeout()
            raise

    def close(self) -> None:
        """Close the browser and stop the thread; safe to call more than once."""
        with self._loop_lock:
            loop, self._loop = self._loop, None
            handle, self._handle = self._handle, None
            self._launch_lock = None
            self._action_lock = None
            thread, self._thread = self._thread, None
        if loop is not None and loop.is_running():
            if handle is not None:
                self._join_close(loop, handle)
            self._drain_loop_tasks(loop)
            with self._loop_lock:
                late_handle, self._handle = self._handle, None
            if late_handle is not None:
                self._join_close(loop, late_handle)
            if loop.is_running():
                loop.call_soon_threadsafe(loop.stop)
        if thread is not None:
            thread.join(_CLOSE_TIMEOUT_SECONDS)

    def _ensure_loop(self) -> asyncio.AbstractEventLoop:
        """The session's event loop, started on its own daemon thread once."""
        with self._loop_lock:
            if (
                self._loop is not None
                and self._thread is not None
                and self._thread.is_alive()
                and self._loop.is_running()
            ):
                return self._loop
            self._loop, self._thread = _start_loop_thread()
            return self._loop

    async def _run_action(self, action: PageAction) -> dict:
        """Serialize *action* against the other calls, then run it on the page.

        The lock is what makes a timeout mean something: the next action starts
        only after this one has finished or been cancelled, so two tool calls
        cannot drive one page at the same time. A driver failure becomes
        `BrowserActionError`, which the tool reports as a sentence; a defect in
        the action itself is not in `_get_browser_errors()` and still raises.
        """
        async with self._get_action_lock():
            page = await self._get_page()
            try:
                return await action(page)
            except _get_browser_errors() as error:
                raise BrowserActionError(str(error)) from error

    def _get_action_lock(self) -> asyncio.Lock:
        """The action lock, created on the loop that will await it."""
        if self._action_lock is None:
            self._action_lock = asyncio.Lock()
        return self._action_lock

    async def _get_page(self) -> "Page":
        """The page to act on, launching the browser when there is none or its page is gone.

        A person closing the window is not a failure the session has to live with:
        the page under the handle is checked before it is handed out, so the next
        action opens a browser of its own instead of driving a closed one forever.
        """
        handle = self._get_live_handle()
        if handle is not None:
            return handle.page
        if self._launch_lock is None:
            self._launch_lock = asyncio.Lock()
        async with self._launch_lock:
            handle = self._get_live_handle()
            if handle is None:
                await self._close_dead_handle()
                handle = await self._open_page()
                self._handle = handle
        return handle.page

    def _get_live_handle(self) -> BrowserPageHandle | None:
        """The handle whose page can still be driven, or `None`."""
        handle = self._handle
        if handle is None or _is_page_closed(handle.page):
            return None
        return handle

    async def _close_dead_handle(self) -> None:
        """Close what a dead browser left behind, then let go of it."""
        handle, self._handle = self._handle, None
        if handle is None:
            return
        try:
            await handle.close()
        except (*_get_browser_errors(), RuntimeError):
            CFG.LOGGER.debug("A closed browser did not close again", exc_info=True)

    def _close_after_timeout(self) -> None:
        """Drop a browser whose action outlived its budget, without masking it."""
        try:
            self.close()
        except (OSError, RuntimeError):
            CFG.LOGGER.debug(
                "Browser session did not close after a timeout", exc_info=True
            )

    def _join_close(self, loop: asyncio.AbstractEventLoop, handle: BrowserPageHandle):
        """Close *handle* on *loop*, and give up rather than wedge on exit."""
        future = asyncio.run_coroutine_threadsafe(handle.close(), loop)
        try:
            future.result(_CLOSE_TIMEOUT_SECONDS)
        except (OSError, RuntimeError):
            # `TimeoutError` is an OSError. A browser already gone, and one that
            # did not close in time, both leave exit to the daemon thread.
            CFG.LOGGER.debug("Browser session did not close cleanly", exc_info=True)

    def _drain_loop_tasks(self, loop: asyncio.AbstractEventLoop) -> None:
        """Cancel and drain remaining tasks on *loop* within the close budget."""
        try:
            future = asyncio.run_coroutine_threadsafe(_cancel_and_drain_tasks(), loop)
            future.result(_CLOSE_TIMEOUT_SECONDS)
        except (OSError, RuntimeError):
            CFG.LOGGER.debug(
                "In-flight browser tasks did not drain cleanly", exc_info=True
            )


async def open_browser_page() -> BrowserPageHandle:
    """Launch the browser this session drives: Chromium with the persistent profile."""
    try:
        # lazy: heavy third-party
        from playwright.async_api import async_playwright

        playwright = await async_playwright().start()
    except ImportError as error:
        raise BrowserUnavailableError(
            "Playwright is not installed. [SYSTEM SUGGESTION]: Tell the user to "
            "install it with `pip install playwright` and "
            "`playwright install chromium`, then retry."
        ) from error
    try:
        return await _launch_browser_page(playwright)
    except BaseException:
        await playwright.stop()
        raise


def get_browser_session() -> BrowserSession:
    """The process's one browser session, created on first use."""
    global _SESSION
    if _SESSION is None:
        _SESSION = BrowserSession()
    return _SESSION


def set_browser_session(session: BrowserSession | None) -> None:
    """Replace the process session; `None` forgets it, closing nothing.

    The seam a test drives a fake browser through, and the seam a person with a
    session of their own can install: the session object is the whole public
    contract, so a fake connector needs no browser to exercise it (ADR-0035).
    """
    global _SESSION
    _SESSION = session


def close_browser_session() -> None:
    """Close the process session if one is open; registered to run at exit."""
    if _SESSION is not None:
        _SESSION.close()


def _get_browser_errors() -> tuple[type[BaseException], ...]:
    """The driver failures an action reports back instead of raising.

    Playwright's own error type covers a timeout, a selector that never
    appeared, a navigation that failed and a driver that went away; `OSError`
    and `ValueError` cover the off-loop calls made around the driver. Named
    rather than `Exception`, so a defect in this module still raises.
    """
    # lazy: heavy third-party, and only a browser that opened reaches this
    try:
        from playwright.async_api import Error
    except ImportError:
        return (OSError, ValueError)
    return (Error, OSError, ValueError)


def _is_page_closed(page: "Page") -> bool:
    """Whether *page* is gone: a tab closed, or a browser closed under it.

    A connector that is not Playwright need not answer `is_closed` at all, and an
    unknown answer counts as alive: relaunching on every action would cost the
    session's cookies, tabs and login for no failure to report.
    """
    is_closed = getattr(page, "is_closed", None)
    if not callable(is_closed):
        return False
    try:
        return bool(is_closed())
    except _get_browser_errors():
        return True


def _start_loop_thread() -> tuple[asyncio.AbstractEventLoop, threading.Thread]:
    """A running event loop and the daemon thread serving it."""
    loop = asyncio.new_event_loop()
    ready = threading.Event()

    def _run_loop() -> None:
        asyncio.set_event_loop(loop)
        loop.call_soon(ready.set)
        try:
            loop.run_forever()
        finally:
            loop.close()

    # Daemon: a browser that never answers must not hold the process open.
    thread = threading.Thread(target=_run_loop, name="zrb-browser", daemon=True)
    thread.start()
    ready.wait(LOCAL_PROCESSING_TIMEOUT_SECONDS)
    return loop, thread


async def _cancel_and_drain_tasks() -> None:
    """Cancel every pending task on the current loop (except self) and await them."""
    current = asyncio.current_task()
    pending = [
        task for task in asyncio.all_tasks() if task is not current and not task.done()
    ]
    if not pending:
        return
    for task in pending:
        task.cancel()
    await asyncio.gather(*pending, return_exceptions=True)


async def _launch_browser_page(playwright: "Playwright") -> BrowserPageHandle:
    """Launch Chromium with the persistent profile, pinned and guarded.

    The page is taken inside the `try` because taking it can fail: a profile
    whose page cannot be listed, and a new tab the browser refuses to open, are
    as much a failed launch as a driver that would not start, and both have to
    release the proxy and the context the launch already owns.
    """
    proxy = PinnedProxy(resolve_proxy_addresses)
    context = None
    try:
        port = await proxy.start()
        context = await playwright.chromium.launch_persistent_context(
            user_data_dir=str(get_browser_profile_dir()),
            headless=CFG.LLM_BROWSER_HEADLESS,
            proxy={"server": f"http://127.0.0.1:{port}"},
        )
        await install_request_guard(context)
        return BrowserPageHandle(
            await _first_page(context), _create_owned_closer(context, proxy, playwright)
        )
    except _get_browser_errors() as error:
        if context is not None:
            await context.close()
        await proxy.close()
        raise BrowserUnavailableError(_create_unavailable_message(error)) from error
    except BaseException:
        if context is not None:
            await context.close()
        await proxy.close()
        raise


def _create_unavailable_message(error: BaseException) -> str:
    """What to tell the model when Chromium itself would not start."""
    return (
        f"Could not open the browser: {error}. [SYSTEM SUGGESTION]: Tell the "
        "user to run `playwright install chromium` (and `pip install playwright` "
        "if it is missing), then retry."
    )


def _create_owned_closer(
    context: "BrowserContext", proxy: PinnedProxy, playwright: "Playwright"
) -> Callable[[], Awaitable[None]]:
    """How the agent's own browser is closed: the profile, the proxy, the driver."""

    async def _close() -> None:
        await _close_all(context.close, proxy.close, playwright.stop)

    return _close


async def _close_all(*closers: Callable[[], Awaitable[None]]) -> None:
    """Close every resource, and report the first failure only after the last try.

    A browser that closed under its context makes `context.close()` raise, and
    the proxy and the driver behind it belong to the same launch: stopping at the
    first failure would leave both running for the rest of the session.
    """
    failure: BaseException | None = None
    for close in closers:
        try:
            await close()
        except (*_get_browser_errors(), RuntimeError) as error:
            failure = failure or error
    if failure is not None:
        raise failure


async def _first_page(context: "BrowserContext") -> "Page":
    """The profile's page if it already has one, else a new tab."""
    pages = context.pages
    return pages[0] if pages else await context.new_page()


atexit.register(close_browser_session)
