"""`list_unread_handles`: finished background commands nobody has polled."""

import asyncio

import pytest

from zrb.llm.capabilities.tool.shell.background import get_shell_background_registry


async def _wait_until_listed(registry, handle: str) -> None:
    for _ in range(100):
        if handle in registry.list_unread_handles():
            return
        await asyncio.sleep(0.05)
    raise AssertionError(f"{handle} never finished")


@pytest.mark.asyncio
async def test_a_finished_command_is_unread_until_it_is_polled():
    registry = get_shell_background_registry()
    handle = await registry.start("true", "", "quick job")

    await _wait_until_listed(registry, handle)
    await registry.collect(handle)

    assert handle not in registry.list_unread_handles()


@pytest.mark.asyncio
async def test_a_running_command_is_not_unread():
    registry = get_shell_background_registry()
    handle = await registry.start("sleep 30", "", "long job")
    try:
        assert handle not in registry.list_unread_handles()
    finally:
        await registry.kill(handle)
