"""`kill_pid` and `terminate_on_cancel` leave no survivor and no zombie."""

import asyncio
import os
from unittest.mock import MagicMock, patch

import psutil
import pytest

from zrb.cmd.command import kill_pid
from zrb.cmd.command.process import terminate_on_cancel


class TestKillPidChildVanishes:
    """A child that exits mid-kill must not spare the rest of the tree."""

    def test_remaining_children_and_parent_are_killed(self):
        gone = MagicMock(pid=11)
        gone.kill.side_effect = psutil.NoSuchProcess(11)
        denied = MagicMock(pid=12)
        denied.kill.side_effect = psutil.AccessDenied(12)
        alive = MagicMock(pid=13)
        parent = MagicMock(pid=10)
        parent.children.return_value = [gone, denied, alive]

        with patch("zrb.cmd.command.process.psutil.Process", return_value=parent):
            kill_pid(10, print_method=lambda *_a, **_k: None)

        alive.kill.assert_called_once()
        parent.kill.assert_called_once()

    def test_parent_already_gone_is_reported(self):
        printed: list[str] = []

        with patch(
            "zrb.cmd.command.process.psutil.Process",
            side_effect=psutil.NoSuchProcess(10),
        ):
            kill_pid(10, print_method=printed.append)

        assert any("already terminated" in m for m in printed)


class TestTerminateOnCancelReaps:
    """After the kill fallback the child is reaped, not left to the GC."""

    @pytest.mark.skipif(
        os.name != "posix", reason="process groups and SIGINT are POSIX-only"
    )
    @pytest.mark.asyncio
    async def test_a_stubborn_child_is_reaped_after_the_kill(self, monkeypatch):
        monkeypatch.setenv("ZRB_CMD_CLEANUP_TIMEOUT", "500")
        proc = await asyncio.create_subprocess_exec(
            "python3",
            "-c",
            "import signal, time\n"
            "signal.signal(signal.SIGINT, signal.SIG_IGN)\n"
            "time.sleep(30)\n",
            start_new_session=True,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        await asyncio.sleep(0.6)

        await terminate_on_cancel(proc, False, lambda *_a, **_k: None)

        assert proc.returncode is not None
