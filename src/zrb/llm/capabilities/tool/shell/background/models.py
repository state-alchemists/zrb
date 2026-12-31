"""Data models and process teardown helpers for background shell commands."""

from __future__ import annotations

import asyncio
import os
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, TypedDict

from zrb.cmd.command import close_transport, terminate_process
from zrb.config.config import CFG
from zrb.llm.capabilities.tool.shell.capture import StreamCapture
from zrb.llm.capabilities.tool.shell.command.process import failed_pipe_stage_note
from zrb.llm.contracts.shared.ambient_state import get_current_chat_session_id

if TYPE_CHECKING:
    from zrb.llm.presentation.ui.any_ui import AnyUI


class BackgroundProcessRow(TypedDict):
    """One background process as `summary` reports it, for the live context."""

    handle: str
    description: str
    returncode: int | None
    seconds: float


class FinishedBackgroundProcessRow(TypedDict):
    """One finished, still-unread process as the live context announces it."""

    handle: str
    returncode: int
    seconds: float
    output_tail: str


def create_background_capture() -> StreamCapture:
    """Create a spill-capped `StreamCapture` for a background shell stream."""
    return StreamCapture(CFG.LLM_MAX_OUTPUT_CHARS, 0, cap_spill=True)


@dataclass
class BackgroundProcess:
    """Runtime state tracked per background shell handle."""

    process: asyncio.subprocess.Process
    stdout_cap: StreamCapture = field(default_factory=create_background_capture)
    stderr_cap: StreamCapture = field(default_factory=create_background_capture)
    description: str = ""
    returncode: int | None = None
    tasks: list[asyncio.Task] = field(default_factory=list)
    deadline: asyncio.TimerHandle | None = None
    owner_session_id: str = ""
    started_at: float = field(default_factory=time.monotonic)
    ui: "AnyUI | None" = None
    stop_requested: bool = False
    waiters: int = 0
    description_given: bool = False
    wake_message: str = ""
    deadline_stopped: bool = False
    wake_sent: bool = False
    pipe_stages: list[int] = field(default_factory=list)
    pid_file: str = ""
    sandbox_note: str = ""
    stdout_read_chars: int = 0
    stderr_read_chars: int = 0
    read_seen: bool = False
    ending_seen: bool = False
    ending_announced: bool = False


def is_foreign_session(bp: BackgroundProcess) -> bool:
    """Whether *bp* belongs to another web chat session than the current caller."""
    current_session_id = get_current_chat_session_id()
    return (
        bool(bp.owner_session_id)
        and bool(current_session_id)
        and bp.owner_session_id != current_session_id
    )


def is_still_running(bp: BackgroundProcess) -> bool:
    """Whether *bp*'s shell or any pipe reader task is still active."""
    return bp.process.returncode is None or any(not task.done() for task in bp.tasks)


async def stop_process(bp: BackgroundProcess) -> None:
    """Terminate *bp*'s process tree and release its tasks and transports."""
    await terminate_process(
        bp.process,
        CFG.LLM_SHELL_KILL_WAIT_TIMEOUT / 1000,
        print_method=CFG.LOGGER.warning,
    )
    release_process(bp)


def release_process(bp: BackgroundProcess) -> None:
    """Cancel reader/wait tasks, cancel deadline timer, close captures and transport."""
    for task in bp.tasks:
        if not task.done():
            task.cancel()
    bp.tasks = []
    if bp.deadline is not None:
        bp.deadline.cancel()
        bp.deadline = None
    bp.stdout_cap.close()
    bp.stderr_cap.close()
    close_transport(bp.process)


def format_ending_words(bp: BackgroundProcess) -> str:
    """Summarize how *bp* ended for a session wake-up message."""
    ended_on_its_own = (
        bp.returncode is not None and bp.returncode >= 0 and not bp.deadline_stopped
    )
    if ended_on_its_own:
        return f"finished (exit {format_exit_with_note(bp)})"
    return f"was stopped (exit {bp.returncode})"


def format_exit_with_note(bp: BackgroundProcess) -> str:
    """Format exit code with any failed pipeline stage note."""
    note = failed_pipe_stage_note(bp.returncode, bp.pipe_stages)
    return f"{bp.returncode}; {note}" if note else f"{bp.returncode}"


def get_queued_message_wait(bp: BackgroundProcess):
    """Return an awaitable that resolves when the owning UI queues a user message."""
    if bp.ui is None:
        return None
    return bp.ui.input.wait_for_queued_message()


def remove_pid_file(path: str) -> None:
    """Remove an adopted command's PID file once its wrapper has written it."""
    if not path:
        return
    try:
        os.remove(path)
    except FileNotFoundError:
        pass
    except OSError as e:
        CFG.LOGGER.debug(f"Could not remove the adopted PID file: {e}")
