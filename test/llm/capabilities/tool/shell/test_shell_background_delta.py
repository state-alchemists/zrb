"""A background handle reads forward, and a finished one is announced once.

A poll used to return the process's whole retained output, so a session that
checked on a long build every turn copied the same log into the transcript
again, and with tool spill off a large result stayed in context for the rest of
the session. A process that ended while nobody was watching surfaced only as
`exited` in a standing row, which is easy to read past.

These pin the two halves of one fix: the handle remembers how much the model
has been shown, and the live context announces an ending whose output nobody
has read — without retiring the handle, because the rest is still there to read.
"""

import asyncio
import re
from contextlib import contextmanager

import pytest
import pytest_asyncio

from zrb.context.context import Context
from zrb.context.shared_context import SharedContext
from zrb.llm.capabilities.prompt.live_context.context import render_live_context
from zrb.llm.capabilities.tool.shell import run_shell_command
from zrb.llm.capabilities.tool.shell.background import (
    create_monitor_process_tool,
    get_shell_background_registry,
)
from zrb.llm.contracts.shared.ambient_state import current_chat_session_id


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


def _handle(text: str) -> str:
    match = re.search(r"Handle: (\S+)", text)
    assert match is not None, text
    return match.group(1).rstrip(".,")


async def _poll_until(registry, handle: str, needle: str, timeout: float = 10.0) -> str:
    """Poll until a response contains ``needle``."""
    deadline = asyncio.get_running_loop().time() + timeout
    result = ""
    while asyncio.get_running_loop().time() < deadline:
        result = registry.poll(handle)
        if needle in result:
            return result
        await asyncio.sleep(0.02)
    raise AssertionError(f"{needle!r} never appeared; last poll was:\n{result}")


def _header_count(text: str) -> int:
    match = re.search(r"\[\+(\d+) chars since the last read\]", text)
    assert match is not None, text
    return int(match.group(1))


@contextmanager
def _session(session_id: str):
    """Bind the registry key the shell tool records a process under."""
    token = current_chat_session_id.set(session_id)
    try:
        yield session_id
    finally:
        current_chat_session_id.reset(token)


def _ctx() -> Context:
    """A real task context carrying the session name the render reads."""
    shared_ctx = SharedContext(input={"interactive": True, "session": "bg-delta"})
    return Context(shared_ctx, "test", 0, "")


@pytest.mark.asyncio
async def test_a_second_read_returns_only_what_was_printed_since_the_first(tmp_path):
    gate = tmp_path / "gate"
    command = (
        "echo FIRST; "
        f"while [ ! -f {gate.as_posix()} ]; do sleep 0.02; done; "
        "echo SECOND; sleep 30"
    )
    handle = await _start_bg(command, "two-stage", str(tmp_path))
    registry = get_shell_background_registry()
    monitor = create_monitor_process_tool()
    try:
        first = await _poll_until(registry, handle, "FIRST")
        gate.touch()
        second = await _poll_until(registry, handle, "SECOND")
    finally:
        await monitor(handle, kill=True)

    assert "FIRST" in first
    assert "SECOND" in second
    assert "FIRST" not in second


@pytest.mark.asyncio
async def test_a_read_with_nothing_new_says_so(tmp_path):
    handle = await _start_bg("echo hello; sleep 30", "greeting", str(tmp_path))
    registry = get_shell_background_registry()
    monitor = create_monitor_process_tool()
    try:
        first = await _poll_until(registry, handle, "hello")
        second = await monitor(handle, wait=0)
    finally:
        await monitor(handle, kill=True)

    assert "hello" in first
    assert "nothing new since the last read" in second
    assert "full=True" in second
    assert "hello" not in second


@pytest.mark.asyncio
async def test_the_header_counts_the_characters_since_the_last_read(tmp_path):
    gate = tmp_path / "gate"
    command = (
        "printf 'hello\\n'; "
        f"while [ ! -f {gate.as_posix()} ]; do sleep 0.02; done; "
        "printf 'world\\n'; sleep 30"
    )
    handle = await _start_bg(command, "two-words", str(tmp_path))
    registry = get_shell_background_registry()
    monitor = create_monitor_process_tool()
    try:
        first = await _poll_until(registry, handle, "hello")
        gate.touch()
        second = await _poll_until(registry, handle, "world")
    finally:
        await monitor(handle, kill=True)

    assert _header_count(first) == len("hello\n")
    assert _header_count(second) == len("world\n")


@pytest.mark.asyncio
async def test_a_finished_unread_process_is_announced_once_with_its_tail():
    with _session("bg-delta-finished"):
        result = await run_shell_command(
            "printf TAILMARK; exit 0", background=True, description="talker"
        )
        handle = _handle(result)
        registry = get_shell_background_registry()
        await _until_exited(registry, handle)
        try:
            first = render_live_context(_ctx())
            second = render_live_context(_ctx())
            read = await create_monitor_process_tool()(handle, wait=5)
        finally:
            await registry.cancel_all()

    # Announced once, with the tail of what it wrote and the facts that end it.
    assert "- Finished background processes" in first
    assert re.search(rf"{re.escape(handle)} \(exited, code 0, \d+s\)", first)
    assert "TAILMARK" in first
    # The next render does not repeat the tail; the handle is still listed.
    assert "- Finished background processes" not in second
    assert handle in second
    assert "TAILMARK" not in second
    # The announcement is not the read: the rest is still on the handle.
    assert "TAILMARK" in read
    assert "The handle has been consumed" in read


async def _until_exited(registry, handle: str, timeout: float = 10.0) -> None:
    """Wait for *handle* to exit, then for its readers to hand the output over."""
    for _ in range(int(timeout / 0.02)):
        row = _row(registry, handle)
        if row is not None and row["returncode"] is not None:
            # `returncode` is recorded before the readers finish, and the tail
            # this test reads is theirs; give them the turn they need.
            await asyncio.sleep(0.2)
            return
        await asyncio.sleep(0.02)
    raise AssertionError(f"{handle} never exited")


def _row(registry, handle: str):
    return next(
        (row for row in registry.summary() if row["handle"] == handle),
        None,
    )


async def _finished_announcement(command: str, description: str) -> str:
    """Run *command* to completion and return the live context that announces it."""
    with _session("bg-delta-announce"):
        result = await run_shell_command(
            command, background=True, description=description
        )
        handle = _handle(result)
        registry = get_shell_background_registry()
        await _until_exited(registry, handle)
        try:
            return render_live_context(_ctx())
        finally:
            await registry.cancel_all()


def _finished_line(text: str) -> str:
    """The one announced line under the finished-processes header."""
    marker = "- Finished background processes"
    assert marker in text, text
    section = text.split(marker, 1)[1]
    return next(
        line.strip() for line in section.splitlines() if line.startswith("  - ")
    )


@pytest.mark.asyncio
async def test_a_whitespace_stdout_does_not_hide_a_failed_stderr():
    """The reviewer's trigger: stdout is a bare newline, and the failure is on
    stderr. Choosing the stream by truthiness lets the newline win and the
    announcement says "(no output)" about a build that failed."""
    text = await _finished_announcement(
        "printf '\\n'; printf 'BUILD FAILED\\n' >&2; exit 1", "build"
    )

    line = _finished_line(text)
    assert "BUILD FAILED" in line
    assert "(no output)" not in line


@pytest.mark.asyncio
async def test_both_streams_are_kept_with_stderr_last():
    text = await _finished_announcement(
        "printf 'OUTMARK\\n'; printf 'ERRMARK\\n' >&2; exit 1", "both"
    )

    line = _finished_line(text)
    assert "OUTMARK" in line
    assert "ERRMARK" in line
    assert line.index("ERRMARK") > line.index("OUTMARK")


@pytest.mark.asyncio
async def test_a_whitespace_only_output_announces_nothing():
    text = await _finished_announcement("printf '\\n \\n'; exit 0", "blank")

    assert _finished_line(text).endswith(": (no output)")


@pytest.mark.asyncio
async def test_another_sessions_finished_process_is_not_announced():
    """The announcement is scoped like the standing rows: a handle belongs to
    the chat that started it, and naming it elsewhere hands one session
    another's output."""
    with _session("bg-delta-owner"):
        result = await run_shell_command(
            "printf THEIRS; exit 0", background=True, description="not yours"
        )
        handle = _handle(result)
        registry = get_shell_background_registry()
        await _until_exited(registry, handle)
        try:
            with _session("bg-delta-other"):
                text = render_live_context(_ctx())
        finally:
            await registry.cancel_all()

    assert handle not in text
    assert "- Finished background processes" not in text
    assert "THEIRS" not in text


@pytest.mark.asyncio
async def test_an_adopted_handle_does_not_replay_what_the_report_showed(tmp_path):
    gate = tmp_path / "gate"
    # Arithmetic rather than the literal markers: the adopted handle's
    # description is the command line, which would otherwise make every poll
    # match the marker before the process printed it.
    command = (
        'echo "$((13*13))-$((11*11))"; '
        f"while [ ! -f {gate.as_posix()} ]; do sleep 0.02; done; "
        'echo "$((17*17))-$((19*19))"; sleep 30'
    )
    result = await run_shell_command(command, timeout=2)
    handle = _handle(result)
    registry = get_shell_background_registry()
    try:
        assert "169-121" in result
        assert "(moved to background after 2s)" in result
        # The report already showed the first marker. The next read must start
        # after it, which the header count shows: the delta is the late marker
        # and its newline only.
        before_gate = await registry.collect(handle)
        assert "nothing new since the last read" in before_gate
        gate.touch()
        after_gate = await _poll_until(registry, handle, "289-361")
    finally:
        await registry.kill(handle)

    assert "289-361" in after_gate
    assert "[+8 chars since the last read]" in after_gate


@pytest.mark.asyncio
async def test_a_full_read_is_the_way_back_to_what_a_read_consumed():
    """Reading forward is one-way, so the retained window stays reachable."""
    with _session("full-read-session"):
        handle = await _start_bg("printf 'MARK-ALPHA\\n'; sleep 5", "worker one")
        registry = get_shell_background_registry()
        first = await _poll_until(registry, handle, "MARK-ALPHA")

        again = registry.poll(handle, full=True)

    assert _header_count(first) > 0
    assert "[whole retained output:" in again
    assert "MARK-ALPHA" in again


@pytest.mark.asyncio
async def test_a_full_read_does_not_move_the_read_position():
    """A full read is a view, not news: the next delta still has nothing new."""
    with _session("full-read-position"):
        handle = await _start_bg("printf 'MARK-BETA\\n'; sleep 5", "worker two")
        registry = get_shell_background_registry()
        await _poll_until(registry, handle, "MARK-BETA")

        registry.poll(handle, full=True)
        after = registry.poll(handle)

    assert "nothing new since the last read" in after
    assert "chars retained" in after
    assert "full=True" in after


@pytest.mark.asyncio
async def test_the_tool_exposes_the_full_read():
    """The model reaches it through `MonitorProcess(handle=..., full=True)`."""
    with _session("full-read-tool"):
        handle = await _start_bg("printf 'gamma\\n'; sleep 5")
        monitor = create_monitor_process_tool()
        await _poll_until(get_shell_background_registry(), handle, "gamma")

        read = await monitor(handle, wait=0, full=True)

    assert "[whole retained output:" in read
    assert "gamma" in read
