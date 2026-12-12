"""The browser tools, driven against a fake page in a real session.

Every call here goes through the real `BrowserSession` — thread, loop, launch
and close — with only the page faked, so the tool bodies, the URL guard and the
ref-to-selector translation are the code under test. Nothing launches Chromium.
"""

import inspect
import socket
from pathlib import Path

import pytest

from zrb.config.config import CFG
from zrb.llm.capabilities.permission import Capability, tool_capability
from zrb.llm.capabilities.tool.web import (
    browser_session,
    browser_tools,
    close_browser_session,
    set_browser_session,
)

# A public answer for every name the tests navigate to, so a guard test does not
# need the network and a private-answer test can still override this.
_PUBLIC_ADDRESS = ("93.184.216.34", 0)


@pytest.fixture(autouse=True)
def _public_resolver(monkeypatch):
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *args, **kwargs: [
            (
                socket.AF_INET,
                socket.SOCK_STREAM,
                socket.IPPROTO_TCP,
                "",
                _PUBLIC_ADDRESS,
            )
        ],
    )


class FakePopupWait:
    """`page.expect_popup()` as Playwright returns it: a wait that ends on exit.

    `__aexit__` is where a click that opened no tab is reported, so a fake that
    raised there is what a real missing popup looks like: the click has already
    happened by then.
    """

    def __init__(self, page: "FakePage") -> None:
        self._page = page

    async def __aenter__(self) -> "FakePopupWait":
        return self

    async def __aexit__(self, exc_type, exc_value, traceback) -> None:
        if exc_value is None and self._page.popup is None:
            raise TimeoutError("this click opened no popup")

    @property
    async def value(self) -> "FakePage | None":
        return self._page.popup


class FakePage:
    """A page that records every call a tool makes and nothing else.

    The signatures mirror `playwright.async_api.Page`; the contract test at the
    end of this file pins them. A fake that accepts `**kwargs` would hide a call
    the real driver rejects -- which is how a `timeout=` on `evaluate` once
    reached a real browser.
    """

    def __init__(self) -> None:
        self.url = "https://example.com/"
        self.calls: list[tuple] = []
        self.timeouts: dict[str, float | None] = {}
        self.outline = '[1] link "Home"\n[2] textbox "Search"'
        self.fail_on: str | None = None
        self.popup: "FakePage | None" = None

    def _record(self, *call) -> None:
        if self.fail_on is not None and call[0] == self.fail_on:
            raise TimeoutError("the page did not answer in time")
        self.calls.append(call)

    def expect_popup(self, predicate=None, *, timeout=None) -> FakePopupWait:
        self._record("expect_popup", timeout)
        return FakePopupWait(self)

    async def goto(self, url, *, wait_until=None, timeout=None, referer=None) -> None:
        self._record("goto", url, wait_until)
        self.timeouts["goto"] = timeout
        self.url = url

    async def title(self) -> str:
        return "Example Domain"

    async def evaluate(self, expression, arg=None) -> str:
        self._record("evaluate", expression)
        return self.outline

    async def click(self, selector, *, timeout=None) -> None:
        self._record("click", selector)
        self.timeouts["click"] = timeout
        self.url = "https://example.com/clicked"

    async def fill(self, selector, value, *, timeout=None) -> None:
        self._record("fill", selector, value)
        self.timeouts["fill"] = timeout

    async def press(self, selector, key, *, timeout=None) -> None:
        self._record("press", selector, key)
        self.timeouts["press"] = timeout

    async def screenshot(
        self, *, path=None, full_page=None, timeout=None, type=None, quality=None
    ) -> None:
        self._record("screenshot", str(path), full_page)
        self.timeouts["screenshot"] = timeout
        Path(path).write_bytes(b"\x89PNG\r\n\x1a\n")


@pytest.fixture
def page():
    """A real session over a fake page, installed as the process session."""
    fake_page = FakePage()

    async def open_page():
        async def close_browser() -> None:
            return None

        return browser_session.BrowserPageHandle(fake_page, close_browser)

    set_browser_session(browser_session.BrowserSession(open_page=open_page))
    yield fake_page
    close_browser_session()
    set_browser_session(None)


@pytest.mark.asyncio
async def test_navigate_opens_the_page_and_reports_where_it_landed(page):
    result = await browser_tools.navigate_browser("https://example.com/docs")

    assert result == {"url": "https://example.com/docs", "title": "Example Domain"}
    assert page.calls[0] == ("goto", "https://example.com/docs", "domcontentloaded")


@pytest.mark.asyncio
async def test_navigate_refuses_a_private_host_before_touching_the_browser(
    page, monkeypatch
):
    """The same guard WebFetch uses: a loopback answer is refused, not fetched."""
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *args, **kwargs: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 0))
        ],
    )

    result = await browser_tools.navigate_browser("http://localhost:8080/admin")

    assert "Refusing to open" in result["error"]
    assert page.calls == []


@pytest.mark.asyncio
async def test_navigate_refuses_a_non_http_scheme(page):
    result = await browser_tools.navigate_browser("file:///etc/passwd")

    assert "Refusing to open" in result["error"]
    assert page.calls == []


@pytest.mark.asyncio
async def test_navigate_reports_a_malformed_url_rather_than_raising(page):
    """`urlsplit` refuses `http://[::1` with a ValueError, which is still a reply."""
    result = await browser_tools.navigate_browser("http://[::1")

    assert result["url"] == "http://[::1"
    assert "could not be checked" in result["error"]
    assert "[SYSTEM SUGGESTION]" in result["error"]
    assert page.calls == []


@pytest.mark.asyncio
async def test_navigate_reports_a_resolver_failure_rather_than_raising(
    page, monkeypatch
):
    """A host that does not resolve is a refusal the model can act on, not a crash."""

    def _no_answer(*args, **kwargs):
        raise socket.gaierror(socket.EAI_NONAME, "nodename nor servname provided")

    monkeypatch.setattr(socket, "getaddrinfo", _no_answer)

    result = await browser_tools.navigate_browser("https://gone.example/")

    assert "does not resolve" in result["error"]
    assert "[SYSTEM SUGGESTION]" in result["error"]
    assert result["url"] == "https://gone.example/"
    assert page.calls == []


@pytest.mark.asyncio
async def test_snapshot_returns_the_outline_as_untrusted_data(page):
    result = await browser_tools.get_browser_snapshot()

    assert result["snapshot"] == page.outline
    assert result["url"] == "https://example.com/"
    assert result["truncated"] is False
    assert "untrusted" in result["content_is"].lower()


@pytest.mark.asyncio
async def test_snapshot_is_cut_to_the_output_budget(page, monkeypatch):
    monkeypatch.setattr(CFG, "LLM_MAX_OUTPUT_CHARS", 10)

    result = await browser_tools.get_browser_snapshot()

    assert result["truncated"] is True
    assert result["snapshot"].startswith("[1] link")
    assert "textbox" not in result["snapshot"]


@pytest.mark.asyncio
async def test_click_takes_a_ref_from_the_snapshot(page):
    await browser_tools.click_browser_target("[2]")

    assert ("click", '[data-zrb-ref="2"]') in page.calls


@pytest.mark.asyncio
async def test_click_passes_a_selector_through_unchanged(page):
    await browser_tools.click_browser_target("#submit")

    assert ("click", "#submit") in page.calls


@pytest.mark.asyncio
async def test_type_fills_the_field_and_submits_only_when_asked(page):
    plain = await browser_tools.type_browser_text("2", "tarantula")
    assert plain["submitted"] is False
    assert ("fill", '[data-zrb-ref="2"]', "tarantula") in page.calls
    assert not [call for call in page.calls if call[0] == "press"]

    submitted = await browser_tools.type_browser_text("2", "tarantula", submit=True)
    assert submitted["submitted"] is True
    assert ("press", '[data-zrb-ref="2"]', "Enter") in page.calls


@pytest.mark.asyncio
async def test_screenshot_lands_beside_the_profile(page, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    # `expanduser` reads HOME on POSIX and USERPROFILE on Windows.
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))

    result = await browser_tools.capture_browser_screenshot()

    saved = Path(result["path"])
    assert saved.is_file()
    assert saved.parent == tmp_path / ".zrb" / "browser" / "screenshots"
    assert saved.suffix == ".png"
    assert ("screenshot", str(saved), True) in page.calls


@pytest.mark.asyncio
async def test_a_page_that_never_answers_comes_back_as_a_reply_not_a_raise(page):
    page.fail_on = "goto"

    result = await browser_tools.navigate_browser("https://example.com/")

    assert "did not answer in time" in result["error"]
    assert "[SYSTEM SUGGESTION]" in result["error"]


@pytest.mark.asyncio
async def test_a_click_that_opens_a_tab_makes_it_the_page_the_next_call_reads(page):
    """The tab is where the action is; a snapshot of the old one is stale markup."""
    page.popup = FakePage()
    page.popup.url = "https://example.com/opened"

    result = await browser_tools.click_browser_target("#open")

    assert result == {
        "url": "https://example.com/opened",
        "title": "Example Domain",
        "opened_new_page": True,
    }
    assert [call[0] for call in page.calls] == ["expect_popup", "click"]
    assert (await browser_tools.get_browser_snapshot())["url"] == (
        "https://example.com/opened"
    )


@pytest.mark.asyncio
async def test_a_click_that_opens_nothing_reports_the_page_it_was_on(page):
    """Most clicks open a panel, not a tab: the wait running out is not a failure."""
    result = await browser_tools.click_browser_target("#submit")

    assert "error" not in result
    assert result["url"] == "https://example.com/clicked"
    assert result["opened_new_page"] is False
    assert ("click", "#submit") in page.calls


@pytest.mark.asyncio
async def test_the_waits_that_have_a_timeout_get_the_page_timeout(
    page, tmp_path, monkeypatch
):
    """A wait with no `timeout=` is a tool that never returns on a wedged page.

    `Page.evaluate` is not one of them: it has no `timeout` parameter, and the
    session's watchdog bounds a snapshot whose page script never returns.
    """
    monkeypatch.setattr(CFG, "LLM_WEB_PAGE_TIMEOUT", 1234)
    # `expanduser` reads HOME on POSIX and USERPROFILE on Windows.
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))

    await browser_tools.navigate_browser("https://example.com/")
    await browser_tools.get_browser_snapshot()
    await browser_tools.type_browser_text("2", "tarantula", submit=True)
    await browser_tools.capture_browser_screenshot()

    assert page.timeouts == {
        "goto": 1234,
        "fill": 1234,
        "press": 1234,
        "screenshot": 1234,
    }


@pytest.mark.asyncio
async def test_the_browser_opens_once_for_every_tool_call(page):
    await browser_tools.navigate_browser("https://example.com/")
    await browser_tools.get_browser_snapshot()
    await browser_tools.click_browser_target("#next")

    assert [call[0] for call in page.calls] == [
        "goto",
        "evaluate",
        "expect_popup",
        "click",
    ]


BROWSER_TOOLS = {
    "BrowserNavigate",
    "BrowserSnapshot",
    "BrowserClick",
    "BrowserType",
    "BrowserScreenshot",
}


def _resolved_tools() -> dict:
    from zrb.context.context import Context
    from zrb.context.shared_context import SharedContext
    from zrb.llm.orchestration.common_tools import apply_common_tools, tool_name

    class RecordingHost:
        def __init__(self) -> None:
            self.tools: list = []
            self.tool_factories: list = []
            self.toolset_factories: list = []

        def append_tool(self, *tool) -> None:
            self.tools.extend(tool)

        def append_tool_factory(self, *factory) -> None:
            self.tool_factories.extend(factory)

        def append_toolset_factory(self, *factory) -> None:
            self.toolset_factories.extend(factory)

    host = RecordingHost()
    apply_common_tools(host)
    ctx = Context(shared_ctx=SharedContext(), task_name="probe", color=0, icon="x")
    resolved = list(host.tools)
    for factory in host.tool_factories:
        produced = factory(ctx)
        resolved.extend(produced if isinstance(produced, list) else [produced])
    return {tool_name(tool): tool for tool in resolved if tool_name(tool)}


def test_the_browser_tools_are_absent_until_the_switch_is_on(monkeypatch):
    """Off means no browser: a window on the screen is the user's decision."""
    monkeypatch.setattr(CFG, "LLM_BROWSER_ENABLED", False)

    assert not (BROWSER_TOOLS & set(_resolved_tools()))


def test_the_switch_ships_all_five_tools_tagged_for_plan_mode(monkeypatch):
    monkeypatch.setattr(CFG, "LLM_BROWSER_ENABLED", True)

    tools = _resolved_tools()
    assert BROWSER_TOOLS <= set(tools)
    # Reading may pass plan mode; pressing a button on a live session may not.
    assert tool_capability(tools["BrowserNavigate"]) is Capability.NETWORK
    assert tool_capability(tools["BrowserSnapshot"]) is Capability.NETWORK
    assert tool_capability(tools["BrowserClick"]) is Capability.EXECUTE
    assert tool_capability(tools["BrowserType"]) is Capability.EXECUTE
    assert tool_capability(tools["BrowserScreenshot"]) is Capability.EDIT


def test_the_fake_page_accepts_only_what_the_real_page_accepts():
    """The fake must not be more permissive than the driver it stands in for.

    A fake that accepts a keyword the real `Page` rejects turns a broken tool
    call into a green test. This is the check that would have caught the
    `evaluate(timeout=...)` call before it reached a real browser.
    """
    page = pytest.importorskip("playwright.async_api").Page
    for name in (
        "goto",
        "evaluate",
        "click",
        "fill",
        "press",
        "screenshot",
        "title",
        "expect_popup",
    ):
        fake = inspect.signature(getattr(FakePage, name))
        real = inspect.signature(getattr(page, name))
        fake_names = {
            parameter.name
            for parameter in fake.parameters.values()
            if parameter.name != "self"
        }
        real_names = {
            parameter.name
            for parameter in real.parameters.values()
            if parameter.name != "self"
        }
        assert fake_names <= real_names, (
            f"FakePage.{name} accepts {sorted(fake_names - real_names)}, which "
            f"playwright.async_api.Page does not"
        )
