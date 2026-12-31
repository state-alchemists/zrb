"""A background command says at its start when it ran outside the sandbox."""

import pytest

from zrb.llm.capabilities.tool.shell import run_shell_command


@pytest.mark.asyncio
async def test_a_fallback_warning_rides_the_background_start_message(monkeypatch):
    # A handle nobody polls still has to report that it ran uncontained.
    class _WarnedRegistry:
        async def start(self, *args, **kwargs):
            return "abc123"

        def get_sandbox_note(self, handle):
            return "[WARNING] sandbox unavailable (nothing here)"

    monkeypatch.setattr(
        "zrb.llm.capabilities.tool.shell.background.get_shell_background_registry",
        lambda: _WarnedRegistry(),
    )
    res = await run_shell_command("sleep 1", background=True)
    assert "[WARNING] sandbox unavailable" in res
    assert "Handle: abc123" in res


@pytest.mark.asyncio
async def test_a_contained_start_says_nothing_extra(monkeypatch):
    class _QuietRegistry:
        async def start(self, *args, **kwargs):
            return "abc123"

        def get_sandbox_note(self, handle):
            return ""

    monkeypatch.setattr(
        "zrb.llm.capabilities.tool.shell.background.get_shell_background_registry",
        lambda: _QuietRegistry(),
    )
    res = await run_shell_command("sleep 1", background=True)
    assert "Started background process." in res
    assert "[WARNING]" not in res


def test_an_unknown_handle_has_no_note():
    # lazy: the registry is imported here so the fakes above stay stand-ins
    from zrb.llm.capabilities.tool.shell.background import (
        get_shell_background_registry,
    )

    assert get_shell_background_registry().get_sandbox_note("no-such-handle") == ""
