import asyncio
import os
from unittest.mock import AsyncMock, MagicMock, patch

import psutil
import pytest

from zrb.cmd.command import kill_pid, run_command, terminate_pid, terminate_process
from zrb.config.config import CFG
from zrb.config.helper import get_windows_posix_shell

# Spawned by name rather than through resolve_shell, so it needs the same
# real-POSIX-shell lookup: PATH's first `bash` on Windows is the WSL launcher.
_BASH = get_windows_posix_shell() or "bash"


class TestKillPidWithChildren:
    """`kill_pid` terminates a process and the children it spawned."""

    def test_kill_pid_with_child_processes(self):
        """A shell's children die with it."""
        import subprocess

        # Start a shell that spawns a child process
        proc = subprocess.Popen([_BASH, "-c", "sleep 60 & sleep 60"])
        pid = proc.pid

        printed_messages = []

        def capture_print(msg, **kwargs):
            printed_messages.append(msg)

        import time

        time.sleep(0.1)  # Let child processes start
        kill_pid(pid, print_method=capture_print)
        proc.wait()

        assert any("illing" in msg for msg in printed_messages)


class TestRunCommandGracefulKill:
    """The timeout kill path when the child ignores SIGINT."""

    @pytest.mark.asyncio
    async def test_run_command_timeout_triggers_graceful_kill(self, monkeypatch):
        """A process that ignores SIGINT is force-killed after the grace window."""
        # Use a script that ignores SIGINT to force the graceful kill timeout
        # The process catches SIGINT but doesn't exit, causing TimeoutError in wait_for
        cmd = [
            "python3",
            "-c",
            (
                "import signal, time\n"
                "signal.signal(signal.SIGINT, signal.SIG_IGN)\n"
                "time.sleep(10)\n"
            ),
        ]
        printed_messages = []
        # The wait before the kill is the knob under test, not a duration to sit out.
        monkeypatch.setenv("ZRB_CMD_CLEANUP_TIMEOUT", "100")

        def capture_print(msg, **kwargs):
            printed_messages.append(msg)

        with pytest.raises(asyncio.TimeoutError):
            await run_command(cmd, print_method=capture_print, timeout=0.5)


class TestReadStreamPrintFallback:
    """The `__read_stream` print fallback when the print method takes no kwargs."""

    @pytest.mark.asyncio
    async def test_run_command_with_print_method_no_end_kwarg(self):
        """A print method without `**kwargs` must not break the run."""

        def print_no_kwargs(msg):
            # Does not accept keyword arguments - triggers the except branch
            pass

        cmd = ["printf", "hello\\nworld"]
        result, return_code = await run_command(cmd, print_method=print_no_kwargs)
        assert return_code == 0


class TestTerminateProcessTree:
    """`terminate_process` branches that depend on psutil's view of the tree."""

    @pytest.mark.asyncio
    async def test_terminate_process_pid_snapshot_no_such_process(self):
        """If the process vanishes before snapshot, _get_process_tree_pids falls back to [pid]."""
        proc = MagicMock()
        proc.returncode = None
        proc.pid = 4321
        proc.wait = AsyncMock(return_value=0)

        printed = []
        with (
            patch(
                "zrb.cmd.command.process.psutil.Process",
                side_effect=psutil.NoSuchProcess(4321),
            ),
            patch("zrb.cmd.command.process.psutil.pid_exists", return_value=False),
            patch("zrb.cmd.command.process.terminate_pid") as term,
            # The fake pid must not reach a real process group.
            patch("zrb.cmd.command.process.os.killpg", create=True),
        ):
            await terminate_process(
                proc, grace_seconds=0.1, print_method=printed.append
            )
        # terminate_pid was still attempted on the snapshotted single pid.
        term.assert_called_once()

    @pytest.mark.asyncio
    async def test_terminate_process_grace_timeout_then_force_kills_survivors(self):
        """A process still alive after the grace window is force-killed via kill_pid."""
        proc = MagicMock()
        proc.returncode = None
        proc.pid = 5555

        async def never_returns():
            await asyncio.sleep(10)

        # wait() never completes within the grace window -> real wait_for times out.
        proc.wait = never_returns

        fake_parent = MagicMock()
        fake_parent.children.return_value = []

        with (
            patch("zrb.cmd.command.process.psutil.Process", return_value=fake_parent),
            patch("zrb.cmd.command.process.psutil.pid_exists", return_value=True),
            patch("zrb.cmd.command.process.terminate_pid"),
            patch("zrb.cmd.command.process.kill_pid") as kill,
            # The fake pid must not reach a real process group.
            patch("zrb.cmd.command.process.os.killpg", create=True),
        ):
            await terminate_process(proc, grace_seconds=0.01)
        # The snapshotted pid was still alive after grace, so kill_pid ran.
        kill.assert_called_once()


class TestTerminatePidErrors:
    """Unexpected errors and vanished children while terminating."""

    def test_terminate_pid_reports_unexpected_termination_error(self):
        """A non-NoSuchProcess error while terminating a child is reported, not raised."""
        child = MagicMock()
        child.pid = 777
        child.terminate.side_effect = RuntimeError("permission denied")

        parent = MagicMock()
        parent.children.return_value = [child]
        parent.terminate.return_value = None

        printed = []
        with patch("zrb.cmd.command.process.psutil.Process", return_value=parent):
            terminate_pid(123, print_method=printed.append)

        assert any("Failed to terminate process 777" in m for m in printed)

    def test_terminate_pid_child_already_gone_is_ignored(self):
        """A child that disappears mid-terminate (NoSuchProcess) is skipped silently."""
        child = MagicMock()
        child.pid = 888
        child.terminate.side_effect = psutil.NoSuchProcess(888)

        parent = MagicMock()
        parent.children.return_value = [child]
        parent.terminate.return_value = None

        printed = []
        with patch("zrb.cmd.command.process.psutil.Process", return_value=parent):
            terminate_pid(123, print_method=printed.append)

        # No "Failed to terminate" message for a vanished child.
        assert not any("Failed to terminate" in m for m in printed)


class TestRunCommandKillFallbacks:
    """`run_command` cleanup fallbacks when the graceful wait fails."""

    @pytest.mark.skipif(
        os.name != "posix", reason="os.killpg (the branch under test) is POSIX-only"
    )
    @pytest.mark.asyncio
    async def test_timeout_killpg_then_force_kill(self, monkeypatch):
        """On timeout, a process that ignores SIGINT is force-killed via kill_pid."""
        printed = []
        monkeypatch.setenv("ZRB_CMD_CLEANUP_TIMEOUT", "100")
        # killpg succeeds, but wait_for on cleanup times out -> kill_pid path.
        with (
            patch("zrb.cmd.command.process.os.killpg") as killpg,
            patch("zrb.cmd.command.process.kill_pid") as kill,
        ):
            # Patch only the cleanup wait_for, not the whole loop, by failing the
            # graceful wait. Easiest reliable trigger: a real stubborn process.
            cmd = [
                "python3",
                "-c",
                (
                    "import signal, time\n"
                    "signal.signal(signal.SIGINT, signal.SIG_IGN)\n"
                    "time.sleep(10)\n"
                ),
            ]
            with pytest.raises(asyncio.TimeoutError):
                await run_command(cmd, print_method=printed.append, timeout=0.3)
        assert killpg.called
        # The stubborn process forced the kill_pid fallback.
        assert kill.called

    @pytest.mark.skipif(
        os.name != "posix", reason="os.killpg (the branch under test) is POSIX-only"
    )
    @pytest.mark.asyncio
    async def test_timeout_killpg_raises_is_swallowed(self):
        """An `os.killpg` that raises (the process is already gone) is swallowed."""
        printed = []
        with patch(
            "zrb.cmd.command.process.os.killpg", side_effect=ProcessLookupError()
        ):
            cmd = ["sleep", "5"]
            with pytest.raises(asyncio.TimeoutError):
                await run_command(cmd, print_method=printed.append, timeout=0.3)


class TestGetCmdStdinInteractive:
    """The interactive branch: with a tty, the child shares the real stdin."""

    @pytest.mark.asyncio
    async def test_interactive_uses_real_stdin_when_tty(self):
        """When interactive and stdin is a tty, the child shares the real stdin."""
        captured = {}

        real_create = asyncio.create_subprocess_exec

        async def fake_create(*args, **kwargs):
            captured["stdin"] = kwargs.get("stdin")
            return await real_create(*args, **kwargs)

        with (
            patch("zrb.cmd.command.process.sys.stdin") as fake_stdin,
            patch(
                "zrb.cmd.command.process.asyncio.create_subprocess_exec",
                side_effect=fake_create,
            ),
        ):
            fake_stdin.isatty.return_value = True
            result, return_code = await run_command(
                ["printf", "hi"], is_interactive=True
            )

        assert return_code == 0
        # Interactive + tty resolves to the real sys.stdin object, not DEVNULL.
        assert captured["stdin"] is fake_stdin


class TestReadStreamErrorBranches:
    """Cover __read_stream's carriage-return-live and generic exception branches."""

    @pytest.mark.asyncio
    async def test_read_stream_shows_carriage_return_progress_without_newline(self):
        """`\\r`-driven progress output (no trailing `\\n`) is still captured/printed."""
        stream = MagicMock()
        # No trailing "\n" at all -- mimics a progress bar that only uses "\r",
        # plus a final chunk once the stream closes (empty bytes == EOF).
        stream.read = AsyncMock(
            side_effect=[b"10%\r50%\r100% done", b""],
        )

        fake_proc = MagicMock()
        fake_proc.pid = 999
        fake_proc.returncode = 0
        fake_proc.stdout = stream
        fake_proc.stderr = stream
        fake_proc.wait = AsyncMock(return_value=0)

        printed = []
        with patch(
            "zrb.cmd.command.process.asyncio.create_subprocess_exec",
            new=AsyncMock(return_value=fake_proc),
        ):
            result, return_code = await run_command(
                ["irrelevant"], print_method=printed.append
            )

        # All three progress segments were printed live, not dropped/batched.
        assert any("10%" in m for m in printed)
        assert any("50%" in m for m in printed)
        assert any("100% done" in m for m in printed)
        assert "100% done" in result.output

    @pytest.mark.asyncio
    async def test_read_stream_generic_exception_breaks_cleanly(self):
        """A stream read exception breaks the read loop without crashing."""
        stream = MagicMock()
        stream.read = AsyncMock(side_effect=RuntimeError("boom"))

        fake_proc = MagicMock()
        fake_proc.pid = 999
        fake_proc.returncode = 0
        fake_proc.stdout = stream
        fake_proc.stderr = stream
        fake_proc.wait = AsyncMock(return_value=0)

        with patch(
            "zrb.cmd.command.process.asyncio.create_subprocess_exec",
            new=AsyncMock(return_value=fake_proc),
        ):
            result, return_code = await run_command(["irrelevant"])

        # The read loop swallowed the RuntimeError and produced empty output.
        assert return_code == 0
        assert result.output == ""

    @pytest.mark.asyncio
    async def test_run_command_does_not_force_no_color(self, monkeypatch):
        """NO_COLOR must not be set on the child env: per convention any
        non-empty value (even "0") disables color, so setting it can only
        strip color, never allow it."""
        monkeypatch.delenv("NO_COLOR", raising=False)
        captured = {}

        real_create = asyncio.create_subprocess_exec

        async def fake_create(*args, **kwargs):
            captured["env"] = kwargs.get("env")
            return await real_create(*args, **kwargs)

        with patch(
            "zrb.cmd.command.process.asyncio.create_subprocess_exec",
            side_effect=fake_create,
        ):
            await run_command(["true"])

        assert "NO_COLOR" not in captured["env"]
        assert captured["env"]["TERM"] == "xterm-256color"

    @pytest.mark.asyncio
    async def test_read_stream_force_flushes_line_exceeding_buffer_limit(
        self, monkeypatch
    ):
        """A line with no `\\r`/`\\n` is force-flushed once it exceeds
        CFG.CMD_BUFFER_LIMIT, instead of growing the buffer without bound."""
        monkeypatch.setattr(CFG, "CMD_BUFFER_LIMIT", 10)
        stream = MagicMock()
        long_line = b"a" * 20
        # No "\r"/"\n" anywhere -- the only way this gets flushed is the
        # buffer-size safety valve. Followed by EOF for both streams.
        stream.read = AsyncMock(side_effect=[long_line, b"", b""])

        fake_proc = MagicMock()
        fake_proc.pid = 999
        fake_proc.returncode = 0
        fake_proc.stdout = stream
        fake_proc.stderr = stream
        fake_proc.wait = AsyncMock(return_value=0)

        printed = []
        with patch(
            "zrb.cmd.command.process.asyncio.create_subprocess_exec",
            new=AsyncMock(return_value=fake_proc),
        ):
            result, return_code = await run_command(
                ["irrelevant"], print_method=printed.append
            )

        assert any("a" * 20 in m for m in printed)
        # The display still gets the line as it arrives; the captured result is
        # what the bound bounds, so it keeps the bound's worth and reports the
        # rest as cut.
        assert result.output == "a" * 10


def _is_gone(pid: int) -> bool:
    try:
        return psutil.Process(pid).status() == psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return True


async def _wait_until_gone(pid: int, timeout: float = 3.0) -> bool:
    deadline = asyncio.get_running_loop().time() + timeout
    while not _is_gone(pid) and asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(0.05)
    return _is_gone(pid)


def _kill_if_alive(pid: int | None) -> None:
    if pid is not None and not _is_gone(pid):
        os.kill(pid, 9)


@pytest.mark.skipif(os.name != "posix", reason="process groups are POSIX-only")
class TestBackgroundChildren:
    """A backgrounded child inherits the output pipes and outlives the shell."""

    @pytest.mark.asyncio
    async def test_a_child_holding_the_pipes_does_not_hold_the_run(self):
        """The shell exits at once while its background child keeps the output
        open. The run ends with the shell — exit code and all — and leaves that
        child running, which is what the command asked for; the open pipes must
        not extend the run."""
        printed = []
        started_at = asyncio.get_running_loop().time()
        result, return_code = await run_command(
            [_BASH, "-c", "sleep 30 & echo $!"],
            print_method=lambda line, **k: printed.append(line),
            timeout=10,
        )
        elapsed = asyncio.get_running_loop().time() - started_at
        child = int(printed[0])
        try:
            assert elapsed < 5, "the run waited for the pipes, not the shell"
            assert return_code == 0
            assert result.output == str(child)
            assert not _is_gone(child)
        finally:
            _kill_if_alive(child)

    @pytest.mark.asyncio
    async def test_run_command_timeout_kills_a_child_that_ignores_sigint(self):
        """An async command of a non-interactive shell ignores SIGINT, and is
        no longer reachable through the shell's pid once the shell is gone."""
        printed = []
        with pytest.raises(asyncio.TimeoutError):
            await run_command(
                [_BASH, "-c", "sleep 30 & echo $!; sleep 30"],
                print_method=lambda line, **k: printed.append(line),
                timeout=0.5,
            )
        child = int(printed[0])
        try:
            assert await _wait_until_gone(child)
        finally:
            _kill_if_alive(child)

    @pytest.mark.asyncio
    async def test_terminate_process_reaches_the_group_after_the_leader_exits(self):
        proc = await asyncio.create_subprocess_exec(
            _BASH,
            "-c",
            "sleep 30 & echo $!",
            stdout=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
        child = int(await proc.stdout.readline())
        try:
            while proc.returncode is None:
                await asyncio.sleep(0.01)
            await terminate_process(proc, grace_seconds=1)
            assert await _wait_until_gone(child)
        finally:
            _kill_if_alive(child)


@pytest.mark.skipif(os.name != "posix", reason="process groups are POSIX-only")
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "pid_reused, signalled", [(True, False), (False, True)], ids=["reused", "free"]
)
async def test_terminate_process_skips_a_reaped_leaders_group_once_its_pid_is_reused(
    pid_reused, signalled
):
    proc = await asyncio.create_subprocess_exec("true", start_new_session=True)
    await proc.wait()

    with (
        patch("zrb.cmd.command.process.psutil.pid_exists", return_value=pid_reused),
        patch("zrb.cmd.command.process.os.killpg") as killpg,
    ):
        await terminate_process(proc, grace_seconds=0)

    assert killpg.called is signalled
