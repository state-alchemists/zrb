"""`!cmd` and external editors run a blocking subprocess; it must not hold the loop."""

import asyncio
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from zrb.llm.presentation.ui.default.ui import UI


def _ui():
    @contextmanager
    def pause():
        yield

    return SimpleNamespace(_capture=SimpleNamespace(pause=pause))


@pytest.mark.asyncio
async def test_other_coroutines_keep_running_while_the_command_runs():
    ticks = 0

    async def tick():
        nonlocal ticks
        while True:
            await asyncio.sleep(0.01)
            ticks += 1

    ticker = asyncio.create_task(tick())
    try:
        await UI.run_interactive_command(_ui(), ["sleep", "0.3"], shell=False)
    finally:
        ticker.cancel()
    assert ticks >= 5
