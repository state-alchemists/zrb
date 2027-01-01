"""Tests for the Linux PID-namespace holder used by `Shell(background=True)`."""

from __future__ import annotations

import asyncio
import os
import signal
import subprocess
import time

import pytest

from zrb.llm.capabilities.tool.shell.command import process as process_mod


def _build_holder_argv(monkeypatch, command: str) -> list[str]:
    """Obtain the holder-wrapped argv through the public `create_sandboxed_shell_argv`."""
    monkeypatch.setattr(
        process_mod, "has_private_pid_namespace", lambda policy, skip=False: True
    )
    monkeypatch.setattr(
        "zrb.llm.capabilities.sandbox.create_sandboxed_argv",
        lambda argv, policy, skip=False: (list(argv), None),
    )
    argv, note = process_mod.create_sandboxed_shell_argv(
        "sh", "-c", command, skip=False, hold=True
    )
    assert note is None
    return argv


@pytest.mark.skipif(os.name != "posix", reason="POSIX sh holder only")
def test_holder_preserves_exit_code_and_ignores_zombies_and_parens_in_comm(
    monkeypatch, tmp_path
):
    """Zombies and dead states (even with parens in comm) do not keep the holder alive."""
    fake_proc = tmp_path / "proc"
    (fake_proc / "1").mkdir(parents=True)
    (fake_proc / "1" / "stat").write_text("1 (bwrap) S 0 1 1 0\n")
    (fake_proc / "42").mkdir()
    (fake_proc / "42" / "stat").write_text("42 (my ) app) Z 1 2 2 0\n")
    (fake_proc / "43").mkdir()
    (fake_proc / "43" / "stat").write_text("43 (dead) X 1 2 2 0\n")

    argv = _build_holder_argv(monkeypatch, "echo hello; exit 17")
    env = {**os.environ, "__ZRB_HOLD_PROC": str(fake_proc)}
    done = subprocess.run(argv, capture_output=True, text=True, env=env, timeout=5)

    assert done.returncode == 17
    assert done.stdout.strip() == "hello"


@pytest.mark.skipif(os.name != "posix", reason="POSIX sh holder only")
def test_holder_exits_cleanly_when_proc_directory_is_absent(monkeypatch, tmp_path):
    """A missing `/proc` (minimal environment) exits right after the command."""
    argv = _build_holder_argv(monkeypatch, "exit 9")
    env = {**os.environ, "__ZRB_HOLD_PROC": str(tmp_path / "no-such-proc")}
    done = subprocess.run(argv, capture_output=True, text=True, env=env, timeout=5)

    assert done.returncode == 9


@pytest.mark.skipif(os.name != "posix", reason="POSIX sh holder only")
@pytest.mark.asyncio
async def test_holder_waits_for_live_descendant_and_exits_when_it_finishes(
    monkeypatch, tmp_path
):
    """A live non-zombie PID in `/proc` holds the namespace open until it exits."""
    fake_proc = tmp_path / "proc"
    (fake_proc / "1").mkdir(parents=True)
    (fake_proc / "1" / "stat").write_text("1 (bwrap) S 0 1 1 0\n")
    child_dir = fake_proc / "99"
    child_dir.mkdir()
    child_stat = child_dir / "stat"
    child_stat.write_text("99 (sleep) S 1 2 2 0\n")

    argv = _build_holder_argv(monkeypatch, "echo started; exit 7")
    env = {**os.environ, "__ZRB_HOLD_PROC": str(fake_proc)}
    proc = await asyncio.create_subprocess_exec(
        *argv,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env,
    )
    try:
        assert proc.stdout is not None
        line = await asyncio.wait_for(proc.stdout.readline(), timeout=5)
        assert line.decode().strip() == "started"
        # Command returned already, yet PID 99 is still alive so holder stays up.
        await asyncio.sleep(0.25)
        assert proc.returncode is None

        # Once PID 99 becomes a zombie / exits, holder exits with command's status.
        child_stat.write_text("99 (sleep) Z 1 2 2 0\n")
        rc = await asyncio.wait_for(proc.wait(), timeout=5)
        assert rc == 7
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()


@pytest.mark.skipif(os.name != "posix", reason="POSIX sh holder only")
@pytest.mark.asyncio
async def test_holder_terminates_promptly_on_sigterm(monkeypatch, tmp_path):
    """MonitorProcess(kill=True) sends SIGTERM; the polling holder exits promptly."""
    fake_proc = tmp_path / "proc"
    (fake_proc / "1").mkdir(parents=True)
    (fake_proc / "1" / "stat").write_text("1 (bwrap) S 0 1 1 0\n")
    (fake_proc / "99").mkdir()
    (fake_proc / "99" / "stat").write_text("99 (daemon) S 1 2 2 0\n")

    argv = _build_holder_argv(monkeypatch, "echo up")
    env = {**os.environ, "__ZRB_HOLD_PROC": str(fake_proc)}
    proc = await asyncio.create_subprocess_exec(
        *argv,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env,
    )
    try:
        assert proc.stdout is not None
        await asyncio.wait_for(proc.stdout.readline(), timeout=5)
        started = time.monotonic()
        proc.send_signal(signal.SIGTERM)
        await asyncio.wait_for(proc.wait(), timeout=3)
        assert time.monotonic() - started < 2.0
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
