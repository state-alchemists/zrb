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
    mark_report_read,
)

#: Minimum seconds between live shell-output repaints.
_LIVE_UPDATE_INTERVAL = 0.5

#: Share of a failed stream's retained text given back to its beginning.
_HEAD_SHARE_OF_FAILED_OUTPUT = 0.4


class _LiveShellUI(Protocol):
    """A UI that shows a command's output as one live, expandable line.

    Neither method is on `AnyUI`: a headless or minimal UI omits them, which is
    why the shell tool narrows to this protocol at the call instead of requiring
    every UI to carry them.
    """

    def update_shell_output(self, key: str, text: str) -> None: ...

    def finish_shell_output(self, key: str, summary: str, full_text: str) -> None: ...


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
    timed_out = reason == MOVE_TIMEOUT
    still_running = handle is not None
    exit_code_str = _exit_code_text(returncode, pipe_stages)
    failed = timed_out or (returncode is not None and returncode != 0)
    stdout_str = _display_text(stdout_cap, failed)
    stderr_str = _display_text(stderr_cap, failed)
    if still_running:
        exit_code_str = (
            "(moved to background so the turn could continue)"
            if reason == MOVE_CUT
            else f"(moved to background after {timeout}s)"
        )
    elif timed_out:
        exit_code_str = "(timed out)"
        stderr_str += f"\nError: Command timed out after {timeout} seconds."

    flooded = stdout_cap.truncated or stderr_cap.truncated
    total_chars = stdout_cap.total_chars + stderr_cap.total_chars
    note = ""
    if flooded and still_running:
        # A dump would close the spill files, and the capture's next overflow
        # would open a *new* one holding only what was written after adoption —
        # a file that claims to be the command's output while starting
        # mid-stream. The live spill is already complete and keeps growing.
        note = _live_overflow_note(stdout_cap, stderr_cap)
    elif flooded:
        dump_path = _dump_full_output(
            command, cwd, stdout_cap, stderr_cap, exit_code_str
        )
        note = _overflow_note(dump_path, failed)
    if drain_notice:
        stderr_str += f"\n{drain_notice}"
    if not still_running:
        # The captures outlive this call when the command is still running.
        stdout_cap.discard()
        stderr_cap.discard()

    suggestion = _suggest_next_step(
        command,
        stdout_str,
        stderr_str,
        timed_out and not still_running,
        timeout,
        flooded,
        total_chars,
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


# A stage killed by SIGPIPE: `git log | head -5` ends that way on purpose.
_SIGPIPE_STATUS = 141


def _exit_code_text(returncode: int | None, pipe_stages: "list[int] | None") -> str:
    """The exit code, with the stage statuses beside a 0 that hides a failure.

    A pipeline exits with its last stage's status, so an earlier stage's
    failure is invisible in the code itself.
    """
    if returncode is None:
        return "(none)"
    stages = pipe_stages or []
    if returncode == 0 and any(s not in (0, _SIGPIPE_STATUS) for s in stages[:-1]):
        return (
            f"0 (but a pipe stage failed: stage statuses {' '.join(map(str, stages))}; "
            "a pipeline exits with its last stage's status)"
        )
    return str(returncode)


def _combine_echo(stdout_cap: StreamCapture, stderr_cap: StreamCapture) -> str:
    """The command's echo so far, stdout then stderr as separate sections
    (their interleaving is not tracked)."""
    sections = []
    if stdout_cap.echoed_text:
        sections.append(stdout_cap.echoed_text)
    if stderr_cap.echoed_text:
        sections.append(f"[stderr]\n{stderr_cap.echoed_text}")
    return "\n".join(sections)


def _format_live_shell_output(text: str) -> str:
    """Two-space indent per line, with a leading newline."""
    return "\n  " + text.replace("\n", "\n  ")


def _moved_to_background_note(handle: str, timeout: int, reason: str) -> str:
    """Report a command that is still alive, and how to reach it."""
    call = f"MonitorProcess(handle='{handle}'"
    tail = (
        f"Call {call}) to read the output it has produced since, "
        f"{call}, wait=30) to block for it, or {call}, kill=True) to stop it. "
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


def _timeout_suggestion(
    timeout: int,
    flooded: bool,
    total_chars: int,
    background_available: bool = True,
) -> str:
    """Tell a hung process apart from one drowning in its own output."""
    if not background_available:
        keep_running = (
            "If it is meant to keep running, background shells are "
            "unavailable while the Linux sandbox uses a private PID "
            "namespace; run it in the foreground or set "
            f"{CFG.ENV_PREFIX}_LLM_SANDBOX_OS_SHELL=off to enable one."
        )
    elif flooded:
        keep_running = "If it is meant to keep running, use background=True instead."
    else:
        keep_running = (
            "If it was meant to keep running (a server, watcher, or tail -f), "
            "re-run it with background=True and check it with MonitorProcess."
        )
    if flooded:
        return (
            "[SYSTEM SUGGESTION]: The command timed out after "
            f"{timeout}s having already produced {total_chars} characters — it "
            "was still writing, not waiting on input. Do not re-run it "
            "unchanged. Re-run a bounded form: scope it to a path, add a "
            "summarizing flag (`git diff --stat`, `--name-only`, `-l`), pipe "
            "through `head`/`wc -l`, or redirect to a file and Grep that. "
            f"{keep_running}"
        )
    return (
        "[SYSTEM SUGGESTION]: The command timed out and the tool terminated "
        f"it — there is nothing left to kill. {keep_running} If it was meant "
        "to finish, do not re-run it unchanged: 'ps aux | grep <name>' tells "
        "you whether anything survived the kill. If nothing did, it was "
        "genuinely too slow or blocked — scope the work to a path, add a "
        "summarizing flag, or pass a non-interactive flag like '-y' or "
        "'CI=true' before retrying. Next time, prefer the bounded form up front."
    )


def _suggest_next_step(
    command: str,
    stdout_str: str,
    stderr_str: str,
    timed_out: bool,
    timeout: int,
    flooded: bool,
    total_chars: int,
    background_available: bool = True,
) -> str:
    """Map a recognizable failure shape to the next action worth taking."""
    suggestion = ""
    combined_output = (stdout_str + stderr_str).lower()
    if timed_out:
        suggestion = _timeout_suggestion(
            timeout, flooded, total_chars, background_available=background_available
        )
    elif "lock" in combined_output and (
        "apt" in command or "brew" in command or "dpkg" in command
    ):
        suggestion = (
            "[SYSTEM SUGGESTION]: A package manager lock was detected. "
            "Another installation process might be running. "
            "Do NOT force kill it immediately. Wait a moment and check running processes."
        )
    elif "permission denied" in combined_output:
        suggestion = (
            "[SYSTEM SUGGESTION]: Permission denied. Look for a user-level "
            "fix first: install to the user's prefix, use a non-privileged "
            "port or path, or check the file's owner and group. Reaching for "
            "sudo is a last resort, and only if it is actually available."
        )
    elif "address already in use" in combined_output or "eaddrinuse" in combined_output:
        suggestion = (
            "[SYSTEM SUGGESTION]: A port is already in use. "
            "Find the holder with 'lsof -i :<port>' or 'ss -tlnp | grep <port>' "
            "before killing or choosing a different port."
        )
    elif "command not found" in combined_output:
        suggestion = (
            "[SYSTEM SUGGESTION]: Command not found. "
            "Check that the tool is installed and on PATH. "
            "If using a virtualenv or nvm/pyenv, verify it is activated."
        )
    elif (
        "no module named" in combined_output or "modulenotfounderror" in combined_output
    ):
        suggestion = (
            "[SYSTEM SUGGESTION]: Python module not found. "
            "Verify the virtualenv is activated and run 'pip install <package>' if missing."
        )
    elif "econnrefused" in combined_output or "connection refused" in combined_output:
        suggestion = (
            "[SYSTEM SUGGESTION]: Connection refused. "
            "The target service may not be running. "
            "Check with 'ps aux | grep <service>' or 'docker ps' before retrying."
        )
    return suggestion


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
