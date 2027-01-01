"""Process-lifetime registry for background shell commands.

``Shell(background=True)`` returns a handle; ``MonitorProcess(handle)`` polls,
waits on or kills it. A read returns only what the process printed since the
previous one. The registry is process-scoped.
"""

from __future__ import annotations

import asyncio
import atexit
import os
import time

from zrb.cmd.command import kill_pid, resolve_shell, wait_for_exit, with_shell_prelude
from zrb.config.config import CFG
from zrb.llm.capabilities.tool.shell import pipe_stream
from zrb.llm.capabilities.tool.shell.background.formatting import (
    format_output_lines,
    format_output_tail,
    format_status_line,
    format_truncation_note,
    format_unknown_handle_message,
)
from zrb.llm.capabilities.tool.shell.background.models import (  # noqa: F401
    BackgroundProcess,
    BackgroundProcessRow,
    FinishedBackgroundProcessRow,
    get_queued_message_wait,
    is_foreign_session,
    is_still_running,
    release_process,
    remove_pid_file,
    stop_process,
)
from zrb.llm.capabilities.tool.shell.background.wake import wake_session, withdraw_wake
from zrb.llm.capabilities.tool.shell.capture import StreamCapture
from zrb.llm.capabilities.tool.shell.command.process import (
    can_track_stages,
    cleanup_temp_file,
    collect_pipe_statuses,
    create_sandboxed_shell_argv,
    prepare_command,
    start_process,
)
from zrb.llm.contracts.shared.agent_state import get_current_ui
from zrb.llm.contracts.shared.ambient_state import get_current_chat_session_id
from zrb.llm.contracts.shared.in_flight_work import (
    register_in_flight_checker,
    register_unread_handle_probe,
)
from zrb.llm.contracts.shared.shell_cut import (
    WaitEnding,
    interrupted_notice,
    wait_for_ending,
    wait_notice,
)
from zrb.util.string.name import get_random_name


def get_shell_background_registry() -> _ShellBackgroundRegistry:
    return _registry


class _ShellBackgroundRegistry:
    """Process-lifetime registry of background shell tasks keyed by handle.

    A web chat session only sees the handles it started: `poll`, `collect`
    and `kill` report another session's handle as unknown. Handles started
    outside a web run (an empty owner) and callers with an empty session stay
    reachable, so the CLI is unaffected.
    """

    def __init__(self) -> None:
        self._procs: dict[str, BackgroundProcess] = {}

    async def start(
        self,
        command: str,
        cwd: str,
        description: str,
        shell: str = "",
        dangerously_skip_sandbox: bool = False,
    ) -> str:
        resolved_shell, shell_flag = resolve_shell(shell)
        # No PID discovery here: the process is a handle, not a command whose
        # children are being reported. The wrapper only records the stages of
        # the last pipeline, so an exit code of 0 does not hide a failed stage.
        wrapped, stage_file = prepare_command(
            command, False, resolved_shell, can_track_stages(shell_flag)
        )
        try:
            # Raises SandboxUnavailableError in fallback="deny" mode. Off-thread
            # so a first-launch bwrap/sandbox-exec probe never stalls the loop.
            argv, sandbox_note = await asyncio.to_thread(
                create_sandboxed_shell_argv,
                resolved_shell,
                shell_flag,
                with_shell_prelude(resolved_shell, wrapped),
                dangerously_skip_sandbox,
                # A handle outlives the shell that started it, and a private
                # PID namespace would take the command down with that shell.
                hold=True,
            )
            proc = await start_process(argv, cwd or os.getcwd())
        except BaseException:
            cleanup_temp_file(stage_file)
            raise
        bp = BackgroundProcess(
            process=proc,
            pid_file=stage_file or "",
            description=description or command,
            owner_session_id=get_current_chat_session_id(),
            ui=get_current_ui(),
            description_given=bool(description),
            # A note about the launch, not output the command wrote: feeding it
            # into `stderr_cap` would count it in the retained output the model
            # polls as a delta, and blame the command for it.
            sandbox_note=sandbox_note or "",
        )
        return self._register(bp)

    def get_sandbox_note(self, handle: str) -> str:
        """The note the sandbox made when *handle* started, or an empty string.

        The start message says it, so a handle nobody polls still reports that
        the command ran without OS-level isolation. It stays out of
        `stderr_cap`: the command did not write it, so it must not count as
        output nor as part of a delta a later read reports.
        """
        bp = self._procs.get(handle)
        return "" if bp is None else bp.sandbox_note

    async def adopt(
        self,
        process: asyncio.subprocess.Process,
        command: str,
        stdout_cap: StreamCapture,
        stderr_cap: StreamCapture,
        pid_file: str | None = None,
        started_at: float | None = None,
    ) -> str:
        """Take over a process its caller stopped waiting on, under a new handle.

        The pipes and the captures are the caller's, still open: whatever the
        process writes from here lands where the timeout report left off, so
        the model can pick the output up without losing what came before it.
        That report already showed everything the captures held, so the handle
        starts reading after it: a poll returns only what the process printed
        from the adoption on, never a replay of the report. The caller has
        already cancelled its own readers, which is why this starts new ones
        rather than reusing them.

        The returned handle expires after
        ``LLM_SHELL_TIMEOUT_BACKGROUND_SECONDS``; a caller that disables
        adoption never gets here.
        """
        bp = BackgroundProcess(
            process=process,
            stdout_cap=stdout_cap,
            stderr_cap=stderr_cap,
            description=command,
            owner_session_id=get_current_chat_session_id(),
            ui=get_current_ui(),
            pid_file=pid_file or "",
            stdout_read_chars=stdout_cap.total_chars,
            stderr_read_chars=stderr_cap.total_chars,
            read_seen=True,
            started_at=time.monotonic() if started_at is None else started_at,
        )
        handle = self._register(bp)
        self._arm_deadline(handle, bp)
        return handle

    def mark_read(self, handle: str) -> None:
        """Record that everything the captures hold has been shown to the model.

        `adopt` seeds the read positions from the captures it takes over, but
        the timeout report that follows is assembled after the new readers have
        started, so it can hold a little more. The caller marks the report as
        read here, which is what keeps the next `MonitorProcess` from returning
        that slice a second time. An unknown handle (the deadline fired first)
        is nothing to record.
        """
        bp = self._procs.get(handle)
        if bp is None:
            return
        bp.stdout_read_chars = bp.stdout_cap.total_chars
        bp.stderr_read_chars = bp.stderr_cap.total_chars

    async def collect(self, handle: str, wait: float = 0.0, full: bool = False) -> str:
        """Poll a handle, blocking up to ``wait`` seconds for exit and full drain.

        The process is not killed on timeout, and an interrupting message ends
        the wait instead of holding the turn: the call then reports itself
        interrupted, keeping the process as it is for the retry. *full* asks for
        everything the handle still retains rather than what is new.
        """
        bp = self._get_visible(handle)
        if bp is None:
            return format_unknown_handle_message(handle)
        if bp.returncode is None and wait > 0:
            capped = min(wait, CFG.LLM_BACKGROUND_WAIT_MAX)
            ending = await self._wait_for_ending(bp, capped)
            # A process that exited as the cut or the message landed is
            # reported, not waited on: `poll` consumes the handle of a finished
            # process.
            if ending is not WaitEnding.EXITED and bp.returncode is None:
                if ending is not WaitEnding.CEILING:
                    return (
                        interrupted_notice(f"MonitorProcess(handle='{handle}', wait=N)")
                        + "\n\n"
                        + self.poll(handle, full)
                    )
                # The poll alone leaves the model believing it waited the time it
                # asked for; the notice says what the wait actually held.
                return f"{self.poll(handle, full)}\n{wait_notice(wait, capped)}"
        return self.poll(handle, full)

    def poll(self, handle: str, full: bool = False) -> str:
        bp = self._get_visible(handle)
        if bp is None:
            return format_unknown_handle_message(handle)
        # The exit is news once: the live context skips a process whose exit a
        # poll has already reported, so the same ending is not given twice.
        if bp.returncode is not None:
            bp.ending_seen = True
        lines = [f"Process: {bp.description}", f"Status: {format_status_line(bp)}"]
        lines.extend(format_output_lines(bp, full))
        truncation_note = format_truncation_note(bp.stdout_cap, bp.stderr_cap)
        if truncation_note:
            lines.append(truncation_note)
        lines.extend(self._create_ending_lines(handle, bp))
        return "\n".join(lines)

    def summary(self, session_id: str | None = None) -> "list[BackgroundProcessRow]":
        """A read-only view of the handles this registry holds.

        Unlike `poll`, this never retires an entry: asking what is running is
        not the consumption that releases a handle. *session_id* filters to one
        owner — a live-context line must not name another chat's processes.
        """
        now = time.monotonic()
        return [
            {
                "handle": handle,
                "description": bp.description,
                "returncode": bp.returncode,
                "seconds": max(now - bp.started_at, 0.0),
            }
            for handle, bp in self._procs.items()
            if _is_owned_by(bp, session_id)
        ]

    def has_live_process(self, session_id: str | None = None) -> bool:
        """Whether a handle this session owns is still running.

        `summary` answers with rows; this answers the one question a caller asks
        before it decides anything: a command still running is a result nobody
        has yet, not a turn that failed to produce one.
        """
        return any(
            is_still_running(bp)
            for bp in self._procs.values()
            if _is_owned_by(bp, session_id)
        )

    def list_unread_handles(self, session_id: str | None = None) -> list[str]:
        """Handles this session owns whose process has finished and was not polled.

        A poll that sees the ending marks it seen, and one that sees the output
        whole retires the handle, so what is left here is a result the model
        was told of (or never was) and did not read.
        """
        return [
            handle
            for handle, bp in self._procs.items()
            if _is_owned_by(bp, session_id)
            and bp.returncode is not None
            and not is_still_running(bp)
            and not bp.ending_seen
        ]

    def announce_finished(
        self, session_id: str | None = None
    ) -> "list[FinishedBackgroundProcessRow]":
        """Finished processes this session owns whose ending nobody has read.

        The live context calls this once per render: an ending the model did not
        poll is reported on the next turn, with the tail of what it wrote,
        instead of surviving only as `exited` in the standing row. Only a
        process whose output is whole is announced — a child that outlived the
        shell can still be writing to the pipes — so the tail is the ending's
        tail, not a slice of it. Each entry is marked announced and keeps its
        handle: this is the announcement, not the read that retires it, so
        `MonitorProcess` still returns the rest. A process whose exit a `poll`
        already reported is skipped, so the same news is not given twice.
        *session_id* filters to one owner, as `summary` does.
        """
        now = time.monotonic()
        rows: "list[FinishedBackgroundProcessRow]" = []
        for handle, bp in self._procs.items():
            returncode = bp.returncode
            if (
                returncode is None
                or not _is_unannounced_ending(bp)
                or not _is_owned_by(bp, session_id)
            ):
                continue
            bp.ending_announced = True
            rows.append(
                {
                    "handle": handle,
                    "returncode": returncode,
                    "seconds": max(now - bp.started_at, 0.0),
                    "output_tail": format_output_tail(bp),
                }
            )
        return rows

    async def kill(self, handle: str) -> str:
        bp = self._get_visible(handle)
        if bp is None:
            return format_unknown_handle_message(handle)
        if not is_still_running(bp):
            return (
                f"Process '{handle}' has already exited (code {bp.process.returncode})."
            )
        await _stop_and_remove_pid_file(bp)
        self._procs.pop(handle, None)
        return f"Killed process '{handle}'."

    async def cancel_all(self) -> None:
        """Kill and reap every background process, so none outlives the event loop."""
        for bp in list(self._procs.values()):
            await _stop_and_remove_pid_file(bp)
        self._procs.clear()

    async def cancel_for_session(self, session_id: str) -> None:
        """Kill every background process owned by *session_id*.

        *session_id* is `ChatSessionManager`'s unique key, not a display name.
        """
        for handle, bp in list(self._procs.items()):
            if bp.owner_session_id != session_id:
                continue
            await _stop_and_remove_pid_file(bp)
            self._procs.pop(handle, None)

    def force_kill_all(self) -> None:
        """Synchronously SIGKILL any running background process.

        Loop-free `atexit` backstop, for when the event loop is already closed.
        Never raises.
        """
        for bp in list(self._procs.values()):
            if bp.process.returncode is None:
                try:
                    kill_pid(bp.process.pid, print_method=CFG.LOGGER.debug)
                except Exception:  # noqa: BLE001 - atexit backstop, must never raise
                    pass
            remove_pid_file(bp.pid_file)
        self._procs.clear()

    def _get_visible(self, handle: str) -> BackgroundProcess | None:
        """The entry for *handle*, unless it is unknown or another session's."""
        bp = self._procs.get(handle)
        if bp is None or is_foreign_session(bp):
            return None
        return bp

    def _register(self, bp: BackgroundProcess) -> str:
        """Store *bp* under a new handle and start the tasks that feed and reap it.

        The tasks are tracked on *bp* so `kill` and `cancel_all` can stop them.
        """
        handle = get_random_name(separator="-", add_random_digit=True)
        self._procs[handle] = bp
        bp.tasks = [
            asyncio.ensure_future(self._read_pipe(handle, bp.process.stdout, "stdout")),
            asyncio.ensure_future(self._read_pipe(handle, bp.process.stderr, "stderr")),
            asyncio.ensure_future(self._wait_exit(handle, bp.process)),
        ]
        return handle

    async def _wait_for_ending(self, bp: BackgroundProcess, seconds: float):
        bp.waiters += 1
        try:
            return await wait_for_ending(
                set(bp.tasks), seconds, get_queued_message_wait(bp)
            )
        finally:
            bp.waiters -= 1

    def _arm_deadline(self, handle: str, bp: BackgroundProcess) -> None:
        seconds = CFG.LLM_SHELL_TIMEOUT_BACKGROUND_SECONDS
        if seconds <= 0:
            return
        loop = asyncio.get_running_loop()
        bp.deadline = loop.call_later(seconds, self._expire, handle)

    def _expire(self, handle: str) -> None:
        """Stop an adopted process that has used up its time in the background.

        What still owes the deadline a stop is not the shell on its own: the
        exit code is recorded the moment the shell exits, while a child it left
        running keeps the pipes — and the work — open. `is_still_running`
        answers for both.

        The entry stays registered and says why, so a poll that arrives after
        the kill explains itself instead of reporting an unknown handle.
        """
        bp = self._procs.get(handle)
        if bp is None or not is_still_running(bp):
            return
        bp.deadline = None
        # Recorded before the stop reaches the process: on Windows the killed
        # process's own exit wakes the session through `_wait_exit`, which
        # would otherwise report a finish.
        bp.deadline_stopped = True
        seconds = CFG.LLM_SHELL_TIMEOUT_BACKGROUND_SECONDS
        bp.stderr_cap.feed(
            f"\n[{CFG.ROOT_GROUP_NAME}] killed after {seconds}s in the background "
            f"({CFG.ENV_PREFIX}_LLM_SHELL_TIMEOUT_BACKGROUND_SECONDS). Start it "
            "again with background=True if it needs longer.\n"
        )
        asyncio.ensure_future(self._stop_adopted(handle))

    async def _stop_adopted(self, handle: str) -> None:
        bp = self._procs.get(handle)
        if bp is None:
            return
        await stop_process(bp)
        # `stop_process` cancels the wait task, so the exit code it would have
        # recorded is set here; a poll after the kill must not read "running".
        bp.returncode = bp.process.returncode
        self._wake_session(handle, bp)

    async def _read_pipe(
        self, handle: str, stream: asyncio.StreamReader | None, name: str
    ) -> None:
        """Feed *stream* line by line into the handle's `name` capture."""
        await pipe_stream.read_stream(
            stream, name, lambda text: self._feed_text(handle, name, text)
        )

    def _feed_text(self, handle: str, name: str, text: str) -> None:
        bp = self._procs.get(handle)
        if bp is None:
            return
        cap = bp.stdout_cap if name == "stdout" else bp.stderr_cap
        cap.feed(text)

    async def _wait_exit(self, handle: str, proc: asyncio.subprocess.Process) -> None:
        # Not `proc.wait()`: that waits for the pipes to close as well, so a
        # child the shell left running (`server &`) holds the exit code back
        # until it ends, and the handle says "running" for a shell that is gone.
        rc = await wait_for_exit(proc)
        bp = self._procs.get(handle)
        if bp is None:
            return
        bp.returncode = rc
        # `poll` calls a process finished only once every task is done, and a
        # wake-up that arrived before the last output was read would send the
        # model to a result that still says "poll once more".
        readers = [t for t in bp.tasks if t is not asyncio.current_task()]
        if readers:
            await asyncio.wait(readers)
        # The wrapper wrote the stages before it exited, and the file goes
        # next: this is the only moment both are true.
        bp.pipe_stages = collect_pipe_statuses(bp.pid_file)
        self._wake_session(handle, bp)
        remove_pid_file(bp.pid_file)

    def _wake_session(self, handle: str, bp: BackgroundProcess) -> None:
        wake_session(handle, bp, is_registered=self._procs.get(handle) is bp)

    def _create_ending_lines(self, handle: str, bp: "BackgroundProcess") -> list[str]:
        """The last rows of a finished process, and the handle it retires.

        A handle whose output is still arriving is not consumed: the last read
        the model makes has to carry the ending, or it is lost with the handle.
        """
        if bp.returncode is None:
            return []
        if not all(task.done() for task in bp.tasks):
            return [
                "The process has finished; output is still being "
                "collected — poll once more for the final output."
            ]
        withdraw_wake(bp)
        release_process(bp)
        self._procs.pop(handle, None)
        return ["The handle has been consumed — the process has finished."]


def _is_owned_by(bp: BackgroundProcess, session_id: str | None) -> bool:
    return session_id is None or bp.owner_session_id == session_id


def _is_unannounced_ending(bp: BackgroundProcess) -> bool:
    return (
        bp.returncode is not None
        and not is_still_running(bp)
        and not bp.ending_seen
        and not bp.ending_announced
    )


async def _stop_and_remove_pid_file(bp: BackgroundProcess) -> None:
    bp.stop_requested = True
    await stop_process(bp)
    remove_pid_file(bp.pid_file)


_registry = _ShellBackgroundRegistry()
atexit.register(_registry.force_kill_all)
register_in_flight_checker(
    "shell_background",
    lambda: get_shell_background_registry().has_live_process(
        get_current_chat_session_id()
    ),
)
register_unread_handle_probe(
    "shell_background",
    lambda: get_shell_background_registry().list_unread_handles(
        get_current_chat_session_id()
    ),
)
