"""What a `MonitorProcess` call waits when the model says nothing about waiting.

A call with no `wait` used to answer "still running" the instant it was made, so
the model learned nothing and asked again — over one week, half of the polls that
came back running were followed by another poll on the same handle, and every one
of them re-sent the whole conversation. The default is now a real wait, and a
running status says how long the process has been going so the next wait can
cover what is left.
"""

import asyncio
import re

import pytest
import pytest_asyncio

from zrb.config.config import CFG
from zrb.llm.capabilities.tool.shell import run_shell_command
from zrb.llm.capabilities.tool.shell.background import (
    create_monitor_process_tool,
    get_shell_background_registry,
)


@pytest_asyncio.fixture(autouse=True)
async def clean_registry():
    yield
    await get_shell_background_registry().cancel_all()


async def _start_bg(command: str, description: str = "") -> str:
    """Start a background command through the public tool and return its handle."""
    msg = await run_shell_command(command, background=True, description=description)
    assert "Handle:" in msg
    return msg.split("Handle:")[1].split(".")[0].strip()


@pytest.mark.asyncio
async def test_a_call_with_no_wait_blocks_for_the_configured_default(monkeypatch):
    """The number a call waits without being told is the setting, not zero."""
    monkeypatch.setattr(CFG, "LLM_BACKGROUND_WAIT_DEFAULT", 1)
    handle = await _start_bg("sleep 30", "sleeper")

    result = await create_monitor_process_tool()(handle)

    assert "[waited 1s]" in result
    assert "running (" in result


@pytest.mark.asyncio
async def test_wait_zero_still_returns_at_once(monkeypatch):
    """A model that wants to look without waiting says so, and is not blocked."""
    monkeypatch.setattr(CFG, "LLM_BACKGROUND_WAIT_DEFAULT", 30)
    handle = await _start_bg("sleep 30", "sleeper")
    loop = asyncio.get_running_loop()

    started = loop.time()
    result = await create_monitor_process_tool()(handle, wait=0)
    held = loop.time() - started

    assert held < 5, f"wait=0 held the turn for {held:g}s"
    assert "[waited" not in result, "nothing was waited, so nothing is reported"
    assert "running (" in result


@pytest.mark.asyncio
async def test_a_running_status_says_how_long_it_has_run():
    """The next wait has to cover what is left, so the poll says what is behind."""
    handle = await _start_bg("sleep 30", "sleeper")

    result = await create_monitor_process_tool()(handle, wait=0)

    assert re.search(r"Status: running \(\d+s\)", result), result
