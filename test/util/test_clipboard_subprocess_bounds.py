"""A clipboard helper that hangs is killed and reaped, not awaited forever."""

import asyncio
import os
import sys

import pytest

from zrb.util.clipboard import _communicate_with_timeout

pytestmark = pytest.mark.skipif(
    os.name != "posix", reason="spawns `sleep`, a POSIX program"
)


async def _spawn_sleeper() -> "asyncio.subprocess.Process":
    return await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        "import time; time.sleep(30)",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )


@pytest.mark.asyncio
async def test_a_hung_helper_is_killed_and_reaped_on_timeout():
    proc = await _spawn_sleeper()

    result = await _communicate_with_timeout(proc, timeout=0.2)

    assert result is None
    assert proc.returncode is not None


@pytest.mark.asyncio
async def test_a_cancelled_wait_kills_and_reaps_the_helper():
    proc = await _spawn_sleeper()
    waiting = asyncio.ensure_future(_communicate_with_timeout(proc, timeout=30))
    await asyncio.sleep(0.2)

    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting

    assert proc.returncode is not None


@pytest.mark.asyncio
async def test_a_helper_that_finishes_in_time_returns_its_output():
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        "print('ok')",
        stdout=asyncio.subprocess.PIPE,
    )

    result = await _communicate_with_timeout(proc, timeout=10)

    assert result is not None
    assert result[0].strip() == b"ok"
