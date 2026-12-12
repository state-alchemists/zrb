"""A delta read counts its output, and only names an earlier read if there was one.

A fresh handle used to say `[+21 chars since the last read]` on the first poll,
pointing at a read that never happened. The count belongs on every delta read;
the reference to the last one belongs on those that follow one. An adopted
handle already had its read — the timeout report showed what it returned — so
its first poll keeps the reference.
"""

import asyncio
import sys

import pytest
import pytest_asyncio

from zrb.llm.capabilities.tool.shell import run_shell_command
from zrb.llm.capabilities.tool.shell.background import (
    create_monitor_process_tool,
    get_shell_background_registry,
)
from zrb.llm.capabilities.tool.shell.capture import StreamCapture


@pytest_asyncio.fixture(autouse=True)
async def clean_registry():
    yield
    await get_shell_background_registry().cancel_all()


async def _start_bg(command: str, description: str = "", cwd: str = "") -> str:
    """Start a background command via the public tool and return its handle."""
    msg = await run_shell_command(
        command, background=True, description=description, cwd=cwd
    )
    assert "Handle:" in msg
    return msg.split("Handle:")[1].split(".")[0].strip()


async def _wait_for_retained(
    registry, handle: str, needle: str, timeout: float = 10.0
) -> None:
    """Wait until *needle* is in what the handle holds, without reading it.

    A full read is a view, not a read: it moves no position and does not make
    the delta poll after it the second read of the handle. Polling for the
    output this way keeps the test from racing the shell for the first read.
    """
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if needle in registry.poll(handle, full=True):
            return
        await asyncio.sleep(0.02)
    raise AssertionError(f"{needle!r} never reached {handle}")


@pytest.mark.asyncio
async def test_a_fresh_handles_first_read_has_no_earlier_read_to_name(tmp_path):
    handle = await _start_bg("printf 'hello\\n'; sleep 30", "greeting", str(tmp_path))
    registry = get_shell_background_registry()
    monitor = create_monitor_process_tool()
    try:
        await _wait_for_retained(registry, handle, "hello")
        first = registry.poll(handle)
    finally:
        await monitor(handle, kill=True)

    assert "[+6 chars]" in first
    assert "since the last read" not in first


@pytest.mark.asyncio
async def test_a_second_read_still_names_the_one_before_it(tmp_path):
    gate = tmp_path / "gate"
    command = (
        "printf 'hello\\n'; "
        f"while [ ! -f {gate.as_posix()} ]; do sleep 0.02; done; "
        "printf 'world\\n'; sleep 30"
    )
    handle = await _start_bg(command, "two words", str(tmp_path))
    registry = get_shell_background_registry()
    monitor = create_monitor_process_tool()
    try:
        await _wait_for_retained(registry, handle, "hello")
        first = registry.poll(handle)
        gate.touch()
        await _wait_for_retained(registry, handle, "world")
        second = registry.poll(handle)
    finally:
        await monitor(handle, kill=True)

    assert "[+6 chars]" in first
    assert "[+6 chars since the last read]" in second
    assert "hello" not in second


@pytest.mark.asyncio
async def test_an_adopted_handles_first_read_names_the_timed_out_report():
    """Adoption starts the positions past what the report showed, so the handle
    has been read: its first poll is not the first read of anything."""
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        "import time; print('ADOPTED-MARK', flush=True); time.sleep(30)",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=True,
    )
    registry = get_shell_background_registry()
    handle = await registry.adopt(
        process, "late talker", StreamCapture(1000, 0), StreamCapture(1000, 0)
    )
    try:
        await _wait_for_retained(registry, handle, "ADOPTED-MARK")
        first = await registry.collect(handle)
    finally:
        await registry.kill(handle)

    # The count is the whole marker plus whichever line ending the platform gave
    # it — two bytes on Windows — so the assertion is on the wording, not the
    # number: what is being checked is that the handle named an earlier read.
    assert "chars since the last read" in first
    assert "ADOPTED-MARK" in first


@pytest.mark.asyncio
async def test_a_first_read_of_a_silent_process_is_not_nothing_new(tmp_path):
    """A line saying "nothing new" needs an earlier read to be new against. A
    process that has printed nothing yet has no earlier read, and says so."""
    handle = await _start_bg("sleep 30", "silent", str(tmp_path))
    registry = get_shell_background_registry()
    monitor = create_monitor_process_tool()
    try:
        first = registry.poll(handle)
    finally:
        await monitor(handle, kill=True)

    assert "[no output yet]" in first
    assert "since the last read" not in first
