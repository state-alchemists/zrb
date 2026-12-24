"""How the background registry renders a process and what it has written."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

from zrb.llm.capabilities.tool.shell.capture import StreamCapture
from zrb.llm.capabilities.tool.shell.command.process import failed_pipe_stage_note
from zrb.util.todo.duration import format_duration

if TYPE_CHECKING:
    from zrb.llm.capabilities.tool.shell.background.models import BackgroundProcess


#: Characters of a finished process's output a live-context line quotes. The
#: line is an announcement, not a read: `MonitorProcess` still returns the rest,
#: so the quote only has to be enough to recognize what ended.
_ANNOUNCE_TAIL_CHARS = 400


def format_unknown_handle_message(handle: str) -> str:
    return (
        f"Unknown handle '{handle}'. "
        "[SYSTEM SUGGESTION]: start a process with Shell "
        "(background=True); a finished handle is consumed by the poll "
        "that reports its exit."
    )


def format_status_line(bp: "BackgroundProcess") -> str:
    """What the status row carries: how long it has been running, or its exit code.

    A running process says how long it has run, because the next `wait` has to
    cover what is left. Without it, a job polled at sixty seconds for ten minutes
    looks the same on every poll, and each poll is a request that re-sends the
    whole conversation.
    """
    if bp.returncode is None:
        elapsed = int(max(0.0, time.monotonic() - bp.started_at))
        return f"running ({format_duration(elapsed)})"
    note = failed_pipe_stage_note(bp.returncode, bp.pipe_stages)
    if note:
        return f"exited (code {bp.returncode}; {note})"
    return f"exited (code {bp.returncode})"


def format_output_lines(bp: "BackgroundProcess", full: bool) -> list[str]:
    """What the handle has to show: the whole retained window, or what is new.

    A full read is a view of what the handle still retains, not news: the
    positions stay where the model left them, so the next delta does not repeat
    what this call showed a second time. It exists because a read is otherwise
    one-way — a compaction can drop what an earlier poll returned, and nothing
    would bring it back.

    A delta read is a read even when it brings nothing, so it is the first one
    that has no earlier read to name.
    """
    if full:
        return [
            f"[whole retained output: {len(_retained(bp))} chars]",
            f"Stdout:\n{bp.stdout_cap.text or '(empty)'}",
            f"Stderr:\n{bp.stderr_cap.text or '(empty)'}",
        ]
    stdout, bp.stdout_read_chars = _read_since(bp.stdout_cap, bp.stdout_read_chars)
    stderr, bp.stderr_read_chars = _read_since(bp.stderr_cap, bp.stderr_read_chars)
    first_read = not bp.read_seen
    bp.read_seen = True
    added = len(stdout) + len(stderr)
    if added == 0:
        return [_nothing_new_line(bp, first_read)]
    since = "" if first_read else " since the last read"
    return [
        f"[+{added} chars{since}]",
        f"Stdout:\n{stdout or '(no new output)'}",
        f"Stderr:\n{stderr or '(no new output)'}",
    ]


def format_output_tail(bp: "BackgroundProcess") -> str:
    """The end of what *bp* wrote, flattened so one announcement stays one line.

    Each stream is flattened before they are joined: a stdout holding only a
    newline is not output, and letting it win would hide the stderr that says
    why the process failed. stderr comes last, so when both wrote something the
    400-character cap keeps the failure rather than the chatter before it.
    """
    flattened = [
        text
        for text in (
            " ".join(bp.stdout_cap.text.split()),
            " ".join(bp.stderr_cap.text.split()),
        )
        if text
    ]
    return " ".join(flattened)[-_ANNOUNCE_TAIL_CHARS:]


def format_truncation_note(stdout_cap: StreamCapture, stderr_cap: StreamCapture) -> str:
    """A `[SYSTEM SUGGESTION]` naming each truncated stream's spill file, or `""`.

    Reuses the streams' spill files so repeated polls don't leak temp files.
    """
    if not (stdout_cap.truncated or stderr_cap.truncated):
        return ""
    parts = []
    for name, cap in (("stdout", stdout_cap), ("stderr", stderr_cap)):
        if cap.truncated:
            cap.flush()
            if cap.spill_path is None:
                saved = "the overflow was not saved to disk"
            else:
                saved = f"full {name} saved to {cap.spill_path}"
                if cap.is_spill_capped:
                    saved = (
                        f"{name} saved up to {cap.spill_max_chars} chars at "
                        f"{cap.spill_path} (the spill file was capped, so later "
                        "output is not on disk)"
                    )
            parts.append(
                f"{name} truncated (kept the tail, {cap.total_chars} chars "
                f"total) — {saved}"
            )
    return (
        "[SYSTEM SUGGESTION]: "
        + "; ".join(parts)
        + ". Grep it to locate a section, then Read that range."
    )


def _read_since(capture: StreamCapture, shown: int) -> "tuple[str, int]":
    """The retained text past *shown* stream characters, and the position after it.

    The capture keeps only its tail, so a read that fell behind the retained
    window starts at the oldest character still held; the truncation notice is
    what says the rest is recoverable from the spill file. Advancing to
    `total_chars` records what this read has consumed, so the next one returns
    only what was printed since.
    """
    text = capture.text
    held_from = capture.total_chars - len(text)
    return text[max(shown - held_from, 0) :], capture.total_chars


def _nothing_new_line(bp: "BackgroundProcess", first_read: bool) -> str:
    """What a read with nothing since the last one says, and where `full` is.

    A first read on a fresh handle that has printed nothing yet is not "nothing
    new": there was no earlier read to be new against.
    """
    retained = len(_retained(bp))
    if retained == 0 and first_read:
        return "[no output yet]"
    if retained == 0:
        return "[nothing new since the last read]"
    return (
        f"[nothing new since the last read; {retained} chars "
        "retained — pass full=True to read them again]"
    )


def _retained(bp: "BackgroundProcess") -> str:
    """What the handle still holds, both streams, for a count or a full read."""
    return f"{bp.stdout_cap.text}{bp.stderr_cap.text}"
