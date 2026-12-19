"""What ends a blocked `MonitorProcess` wait, and what the call says about it.

A wait is not work, so a message the user sent ends it and the handle is kept:
nothing was cancelled, and the same call picks the wait up once the words are
read. The ceiling is the fallback for a wait where no event happens, and it has
to say how long it really held — the poll alone leaves the model planning a turn
around time it never spent.
"""

import asyncio

import pytest
import pytest_asyncio

from zrb.config.config import CFG
from zrb.llm.capabilities.tool.shell.background import get_shell_background_registry
from zrb.llm.capabilities.tool.shell.background.models import (
    BackgroundProcess as _BackgroundProcess,
)
from zrb.llm.capabilities.tool.shell.background.models import (
    format_ending_words as _ending_words,
)
from zrb.llm.contracts.shared.agent_state import current_ui


class _QueueUI:
    """The input role of a UI whose queue can be told a message arrived."""

    def __init__(self) -> None:
        self.arrived = asyncio.Event()

    # The registry reaches the queue through the UI's input role.
    input = property(lambda self: self)

    async def wait_for_queued_message(self) -> None:
        await self.arrived.wait()

    def submit_message(self, user_message, source) -> None:
        pass


@pytest.fixture
def ui():
    bound = _QueueUI()
    token = current_ui.set(bound)  # type: ignore[arg-type]
    yield bound
    current_ui.reset(token)


@pytest_asyncio.fixture(autouse=True)
async def clean_registry():
    yield
    await get_shell_background_registry().cancel_all()


def _running_handles(registry) -> list[str]:
    return [row["handle"] for row in registry.summary()]


@pytest.mark.asyncio
async def test_a_queued_message_ends_the_wait_and_the_handle_stays(ui):
    registry = get_shell_background_registry()
    handle = await registry.start("sleep 30", "", "Long job")
    asyncio.get_running_loop().call_later(0.05, ui.arrived.set)

    result = await registry.collect(handle, wait=30)

    assert result.startswith("[interrupted]")
    # The retry must carry a wait: `MonitorProcess(handle)` alone defaults to
    # wait=0, so it would answer "still running" the instant it is called.
    assert f"MonitorProcess(handle='{handle}', wait=N)" in result
    assert "Long job" in result  # the poll travels with the notice
    assert handle in _running_handles(registry), "nothing was cancelled"


@pytest.mark.asyncio
async def test_the_ceiling_says_how_long_the_wait_really_held(ui, monkeypatch):
    monkeypatch.setattr(CFG, "LLM_BACKGROUND_WAIT_MAX", 1)
    registry = get_shell_background_registry()
    handle = await registry.start("sleep 30", "", "Long job")

    result = await registry.collect(handle, wait=30)

    assert "[waited 1s of the 30s asked for" in result
    assert "running" in result
    assert handle in _running_handles(
        registry
    ), "the ceiling stops the wait, not the work"


def _ending(returncode: int, deadline_stopped: bool = False) -> str:
    record = _BackgroundProcess(process=object())  # type: ignore[arg-type]
    record.returncode = returncode
    record.deadline_stopped = deadline_stopped
    return _ending_words(record)


def test_a_deadline_stop_is_a_stop_whatever_code_the_platform_reports():
    """A killed process reports a negative code on POSIX and a positive one on
    Windows, so the record — not the sign — says who ended it."""
    assert _ending(15, deadline_stopped=True) == "was stopped (exit 15)"
    assert _ending(-15) == "was stopped (exit -15)"
    assert _ending(0) == "finished (exit 0)"
