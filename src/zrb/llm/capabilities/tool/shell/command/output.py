"""How a shell command's live line, report and next step are rendered."""

import os
import tempfile
import time
from collections.abc import Callable
from typing import Protocol, cast

from zrb.config.config import CFG
from zrb.llm.capabilities.tool.shell.capture import StreamCapture
from zrb.llm.capabilities.tool.shell.command.process import (
    MOVE_CUT,
    MOVE_TIMEOUT,
    failed_pipe_stage_note,
    mark_report_read,
)
from zrb.llm.capabilities.tool.shell.command.suggestion import suggest_next_step

#: Minimum seconds between live shell-output repaints.
_LIVE_UPDATE_INTERVAL = 0.5

#: Share of a failed stream's retained text given back to its beginning.
_HEAD_SHARE_OF_FAILED_OUTPUT = 0.4


def get_live_shell_ui(ui: object) -> "_LiveShellUI | None":
    """*ui* as a live shell renderer, or None when it cannot render one."""
    if ui is None:
        return None
    if not callable(getattr(ui, "update_shell_output", None)):
        return None
    if not callable(getattr(ui, "finish_shell_output", None)):
        return None
    return cast("_LiveShellUI", ui)


def create_stream_captures(
    max_chars: int, supports_live_collapse: bool
) -> tuple[StreamCapture, StreamCapture]:
    """A stdout/stderr capture pair; no console echo when the UI shows a live line.

    Capped only by the command's own timeout, so the full-output dump these
    captures feed is the whole stream. The cap belongs to a background process,
    which has no deadline; an adopted foreground capture keeps this one, and the
    time it may then run in the background bounds it instead.
    """
    echo_cap = CFG.LLM_MAX_CONSOLE_OUTPUT_CHARS
    return (
        StreamCapture(
            max_chars,
            echo_cap,
            print_live=not supports_live_collapse,
            cap_spill=False,
        ),
        StreamCapture(
            max_chars,
            echo_cap,
            print_live=not supports_live_collapse,
            cap_spill=False,
        ),
    )


def create_live_shell_output_pusher(
    ui: "_LiveShellUI",
    key: str,
    stdout_cap: StreamCapture,
    stderr_cap: StreamCapture,
) -> "Callable[[], None]":
    """Build a callback pushing the combined echo to `key`'s live line,
    throttled to `_LIVE_UPDATE_INTERVAL` (each update is an O(buffer) splice).
    Skipped updates lose nothing: `finish_shell_output` uses the full echo.
    UI errors are swallowed.
    """
    last_update = 0.0

    def _push() -> None:
        nonlocal last_update
        now = time.monotonic()
        if now - last_update < _LIVE_UPDATE_INTERVAL:
            return
        last_update = now
        try:
            ui.update_shell_output(
                key,
                _format_live_shell_output(_combine_echo(stdout_cap, stderr_cap)),
            )
        except Exception as e:  # noqa: BLE001
            CFG.LOGGER.debug(f"Live shell output push failed: {e}")

    return _push


def finish_shell_output(
    ui: "_LiveShellUI",
    key: str,
    stdout_cap: StreamCapture,
    stderr_cap: StreamCapture,
) -> None:
    """Collapse `key`'s live line into a one-line, expandable summary.

    Runs on every exit path so an aborted command never leaves its echo open.
    """
    try:
        full = _combine_echo(stdout_cap, stderr_cap)
        if not full:
            return
        char_count = len(full.strip())
        collapsed = _format_live_shell_output(f"💻 Output ({char_count} chars)")
        ui.finish_shell_output(key, collapsed, _format_live_shell_output(full))
    except Exception as e:  # noqa: BLE001
        CFG.LOGGER.debug(f"Final shell output capture failed: {e}")


def present_result(
    result: str,
    sandbox_note: "str | None",
    handle: "str | None",
    timeout: int,
    reason: str = "",
) -> str:
    """The sandbox note above the report, the background handle below it.

    An adopted handle is told here that the report is out: the report is the
    read of what its captures held, assembled after the registry's readers
    started, so a poll from now on must return only what came after it.
    """
    if sandbox_note:
        result = f"{sandbox_note}\n{result}"
    if handle is not None:
        result = f"{result}\n{_moved_to_background_note(handle, timeout, reason)}"
        mark_report_read(handle)
    return result


def format_output(
    command: str,
    cwd: str,
    stdout_cap: StreamCapture,
    stderr_cap: StreamCapture,
    returncode: int | None,
    bg_pids: list[int],
    reason: str,
    timeout: int,
    drain_notice: str | None = None,
    handle: "str | None" = None,
    background_available: bool = True,
    pipe_stages: "list[int] | None" = None,
) -> str:
    """Formats the command execution result into a readable string.

    *reason* is what ended the wait early — ``""`` when the command finished on
    its own — and *handle* is set when the command was moved to the background
    instead of being killed. Its captures outlive this call and the entry in
    the registry keeps feeding them. *background_available* false tells the
    timeout advice not to recommend a background run the sandbox will refuse.
    *pipe_stages* is the status of each stage of the command's last pipeline.
    """
    still_running = handle is not None
    timed_out = reason == MOVE_TIMEOUT and not still_running
    failed = reason == MOVE_TIMEOUT or (returncode is not None and returncode != 0)
    stdout_str = _display_text(stdout_cap, failed)
    stderr_str = _display_text(stderr_cap, failed)
    exit_code_str = _describe_exit(
        returncode, pipe_stages, reason, still_running, timeout
    )
    if timed_out:
        stderr_str += f"\nError: Command timed out after {timeout} seconds."

    flooded = stdout_cap.truncated or stderr_cap.truncated
    note = ""
    if flooded:
        note = _create_overflow_note(
            command, cwd, stdout_cap, stderr_cap, exit_code_str, failed, still_running
        )
    if drain_notice:
        stderr_str += f"\n{drain_notice}"
    if not still_running:
        # The captures outlive this call when the command is still running.
        stdout_cap.discard()
        stderr_cap.discard()

    suggestion = suggest_next_step(
        command,
        stdout_str,
        stderr_str,
        timed_out,
        timeout,
        flooded,
        stdout_cap.total_chars + stderr_cap.total_chars,
        background_available=background_available,
    )
    return _assemble_output(
        command,
        cwd,
        stdout_str,
        stderr_str,
        exit_code_str,
        bg_pids,
        note,
        suggestion,
    )


class _LiveShellUI(Protocol):
    """A UI that shows a command's output as one live, expandable line.

    Neither method is on `AnyUI`: a headless or minimal UI omits them, which is
    why the shell tool narrows to this protocol at the call instead of requiring
    every UI to carry them.
    """

    def update_shell_output(self, key: str, text: str) -> None: ...

    def finish_shell_output(self, key: str, summary: str, full_text: str) -> None: ...


def _format_live_shell_output(text: str) -> str:
    """Two-space indent per line, with a leading newline."""
    return "\n  " + text.replace("\n", "\n  ")


def _combine_echo(stdout_cap: StreamCapture, stderr_cap: StreamCapture) -> str:
    """The command's echo so far, stdout then stderr as separate sections
    (their interleaving is not tracked)."""
    sections = []
    if stdout_cap.echoed_text:
        sections.append(stdout_cap.echoed_text)
    if stderr_cap.echoed_text:
        sections.append(f"[stderr]\n{stderr_cap.echoed_text}")
    return "\n".join(sections)


def _moved_to_background_note(handle: str, timeout: int, reason: str) -> str:
    """Report a command that is still alive, and how to reach it."""
    call = f"MonitorProcess(handle='{handle}'"
    tail = (
        f"Call {call}, wait=0) to read the output it has produced since, "
        f"{call}, wait=120) to block for it, or {call}, kill=True) to stop it. "
        "Do not run the command again: that starts a second copy. zrb kills it "
        f"after {CFG.LLM_SHELL_TIMEOUT_BACKGROUND_SECONDS}s in the background."
    )
    if reason == MOVE_CUT:
        return (
            f"Handle: {handle}\n"
            "[SYSTEM SUGGESTION]: The user sent a message that needs this turn "
            "while the command was running, so the command was moved to the "
            f"background as '{handle}' instead of holding the turn. Read the "
            "message first. It was NOT killed, and the work it has already done "
            f"is not lost. {tail}"
        )
    return (
        f"Handle: {handle}\n"
        f"[SYSTEM SUGGESTION]: The command did not finish within {timeout}s, so "
        f"it is still running in the background as '{handle}'. It was NOT "
        "killed, and the work it has already done is not lost. " + tail
    )


def _display_text(capture: StreamCapture, failed: bool) -> str:
    """The stream as the model sees it: whole when it fits, else the useful end.

    A command that succeeded ends with its result, so its tail is the part
    worth keeping. A failed one announces its cause at the top — the first
    traceback line, the first compiler error — and only summarizes it at the
    bottom, so it keeps both.
    """
    if failed and capture.truncated:
        return _head_and_tail(capture)
    return capture.text


def _head_and_tail(capture: StreamCapture) -> str:
    """A failed stream's beginning and end, within the text already retained."""
    budget = len(capture.text)
    head = capture.head_text(int(budget * _HEAD_SHARE_OF_FAILED_OUTPUT))
    tail = capture.text[-(budget - len(head)) :] if budget > len(head) else ""
    elided = capture.total_chars - len(head) - len(tail)
    if elided <= 0:
        return capture.text
    return f"{head}\n… [{elided} characters elided] …\n{tail}"


def _describe_exit(
    returncode: int | None,
    pipe_stages: "list[int] | None",
    reason: str,
    still_running: bool,
    timeout: int,
) -> str:
    if still_running:
        if reason == MOVE_CUT:
            return "(moved to background so the turn could continue)"
        return f"(moved to background after {timeout}s)"
    if reason == MOVE_TIMEOUT:
        return "(timed out)"
    return _exit_code_text(returncode, pipe_stages)


def _exit_code_text(returncode: int | None, pipe_stages: "list[int] | None") -> str:
    """The exit code, with the stage statuses beside a 0 that hides a failure."""
    if returncode is None:
        return "(none)"
    note = failed_pipe_stage_note(returncode, pipe_stages)
    return f"{returncode} ({note})" if note else str(returncode)


def _create_overflow_note(
    command: str,
    cwd: str,
    stdout_cap: StreamCapture,
    stderr_cap: StreamCapture,
    exit_code_str: str,
    failed: bool,
    still_running: bool,
) -> str:
    if still_running:
        # A dump would close the spill files, and the capture's next overflow
        # would open a *new* one holding only what was written after adoption —
        # a file that claims to be the command's output while starting
        # mid-stream. The live spill is already complete and keeps growing.
        return _live_overflow_note(stdout_cap, stderr_cap)
    dump_path = _dump_full_output(command, cwd, stdout_cap, stderr_cap, exit_code_str)
    return _overflow_note(dump_path, failed)


def _live_overflow_note(stdout_cap: StreamCapture, stderr_cap: StreamCapture) -> str:
    """Name the spill files a command that is still running keeps writing into.

    Unlike `_overflow_note`'s dump, these files are not a snapshot: the capture
    appends to them for as long as the process lives, so they hold the output
    from the start of the command, not from the moment it was adopted.
    """
    live = []
    for name, capture in (("stdout", stdout_cap), ("stderr", stderr_cap)):
        if capture.truncated and capture.spill_path:
            capture.flush()
            live.append(f"{name} in {capture.spill_path}")
    if not live:
        return ""
    return (
        "[SYSTEM SUGGESTION]: Output truncated (kept the beginning and the "
        f"end). The complete output is still being appended to {'; '.join(live)} "
        "— the same path MonitorProcess reports. Grep it to locate a section, "
        "then Read that range."
    )


def _dump_full_output(
    command: str,
    cwd: str,
    stdout_cap: StreamCapture,
    stderr_cap: StreamCapture,
    exit_code_str: str,
) -> str | None:
    """Persist untruncated output to a temp file; return its path, or None on failure."""
    # Not deleted here; the OS reaps its temp dir.
    try:
        fd, path = tempfile.mkstemp(prefix="zrb_shell_", suffix=".log")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(
                f"Command: {command}\nDirectory: {cwd}\nExit Code: {exit_code_str}\n\n"
            )
            f.write("=== STDOUT ===\n")
            stdout_cap.write_full(f)
            f.write("\n\n=== STDERR ===\n")
            stderr_cap.write_full(f)
            f.write("\n")
        return path
    except Exception:
        return None


def _overflow_note(dump_path: str | None, failed: bool) -> str:
    """What the model is told about output that did not fit."""
    if not dump_path:
        return ""
    kept = "the beginning and the end of a failed command" if failed else "the tail"
    return (
        f"[SYSTEM SUGGESTION]: Output truncated (kept {kept}). Full "
        f"stdout/stderr saved to {dump_path} — Grep it to locate sections, "
        "then Read."
    )


def _assemble_output(
    command: str,
    cwd: str,
    stdout_str: str,
    stderr_str: str,
    exit_code_str: str,
    bg_pids: list[int],
    overflow_note: str,
    suggestion: str,
) -> str:
    output_parts = [
        f"Command: {command}",
        f"Directory: {cwd}",
        f"Stdout:\n{stdout_str.strip() or '(empty)'}",
        f"Stderr:\n{stderr_str.strip() or '(empty)'}",
        f"Exit Code: {exit_code_str}",
        f"Background PIDs: {', '.join(map(str, bg_pids)) if bg_pids else '(none)'}",
    ]
    if overflow_note:
        output_parts.append(f"\n{overflow_note}")
    if suggestion:
        output_parts.append(f"\n{suggestion}")
    return "\n".join(output_parts)
