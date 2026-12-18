"""Process-lifetime registry for background shell commands.

``Shell(background=True)`` returns a handle; ``MonitorProcess(handle)`` polls,
waits on or kills it. A read returns only what the process printed since the
previous one. The registry is process-scoped.
"""

from __future__ import annotations

import asyncio
import atexit
import codecs
import os
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, TypedDict

from zrb.cmd.command import (
    close_transport,
    create_yielding_argv,
    kill_pid,
    resolve_shell,
    terminate_process,
    wait_for_exit,
    with_shell_prelude,
)
from zrb.config.config import CFG
from zrb.llm.capabilities.sandbox import (
    create_sandboxed_argv,
    get_effective_sandbox_policy,
)
from zrb.llm.capabilities.tool.shell.background.formatting import (
    _output_lines,
    _output_tail,
    _status_line,
    _truncation_note,
)
from zrb.llm.capabilities.tool.shell.capture import StreamCapture
from zrb.llm.capabilities.tool.shell.command.process import (
    can_track_stages,
    cleanup_temp_file,
    collect_pipe_statuses,
    failed_pipe_stage_note,
    prepare_command,
)
from zrb.llm.contracts.shared.agent_state import get_current_ui
from zrb.llm.contracts.shared.ambient_state import get_current_chat_session_id
from zrb.llm.contracts.shared.in_flight_work import register_in_flight_checker
from zrb.llm.contracts.shared.input_source import BACKGROUND_INPUT
from zrb.llm.contracts.shared.shell_cut import (
    WaitEnding,
    interrupted_notice,
    wait_for_ending,
    wait_notice,
)
from zrb.util.string.name import get_random_name

if TYPE_CHECKING:
    from zrb.llm.presentation.ui.any_ui import AnyUI


#: asyncio's default 64KB `StreamReader` limit makes `readline()` raise on a
#: single long line (minified JS, one-line JSON logs), losing all output. The
#: foreground `start_process` uses the same 8MB ceiling; `_read_pipe` turns the
#: over-limit case into a visible truncation notice and keeps draining the
#: stream, so the child is never left blocked on a full pipe.
_PIPE_LIMIT = 8 * 1024 * 1024

#: Bytes read per `read()` once a line has overrun `_PIPE_LIMIT`. `read(n)` is
#: not subject to the line limit, so this is how the rest of the stream keeps
#: moving while the capture's own budgets bound what is kept.
_DRAIN_CHUNK_SIZE = 64 * 1024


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


def _create_capture() -> StreamCapture:
    # echo=0: background output is never mirrored to the console.
    # cap_spill: a background process has no deadline, so its spill file stops
    # at `SPILL_MAX_CHARS`; a foreground capture is bounded by its timeout.
    return StreamCapture(CFG.LLM_MAX_OUTPUT_CHARS, 0, cap_spill=True)


@dataclass
class _BackgroundProcess:
    process: asyncio.subprocess.Process
    stdout_cap: StreamCapture = field(default_factory=_create_capture)
    stderr_cap: StreamCapture = field(default_factory=_create_capture)
    description: str = ""
    returncode: int | None = None
    tasks: list[asyncio.Task] = field(default_factory=list)
    # Set only for a process moved here after its timeout: its time in the
    # background is bounded. A process started with `background=True` has none.
    deadline: asyncio.TimerHandle | None = None
    # The unique `ChatSessionManager` session_id (not the display name); ""
    # outside a web chat run.
    owner_session_id: str = ""
    # Monotonic start, so a live-context summary can say how long it has run.
    started_at: float = field(default_factory=time.monotonic)
    # The UI of the run that started this process: where its ending is
    # reported, because the registry outlives any one turn and has no other way
    # to reach the session that is waiting on it. None for a run with no UI.
    ui: "AnyUI | None" = None
    # Set when the model, the user or a shutdown asked for the stop. A stop
    # someone asked for is not news to the session, so it is not reported.
    stop_requested: bool = False
    # How many `MonitorProcess(wait=...)` calls are blocked on this process
    # right now. They return the ending themselves, so a wake-up would repeat it.
    waiters: int = 0
    # Whether the caller wrote a description, as opposed to `description` being
    # the command line: a command line can hold a credential, so it never goes
    # into the transcript on its own.
    description_given: bool = False
    # The wake-up this process queued, kept so that consuming the handle can
    # take it back before it starts a turn about something already read.
    wake_message: str = ""
    # The deadline is this registry's own kill, and it is recorded rather than
    # read off the exit code: a killed process reports a negative code on POSIX
    # and a positive one on Windows, so the sign is not what says who stopped it.
    deadline_stopped: bool = False
    # Whether the session has been told, so the two ways an ending is noticed
    # (the exit wait and the deadline stop) cannot both tell it.
    wake_sent: bool = False
    # The status of each stage of the command's last pipeline, read from the
    # wrapper's file when the process exits; empty when it recorded none.
    pipe_stages: list[int] = field(default_factory=list)
    # The wrapper's file: set for a process started here, and for one adopted at
    # a timeout. The wrapper appends its pipe stages (and, for an adopted one,
    # its background PIDs) when it exits, so the caller must not delete the file
    # before then; this entry removes it once the write is done.
    pid_file: str = ""
    # How many characters of each stream the model has been shown. A read
    # returns only what lies past this position, so polling a process does not
    # copy its whole retained output into the transcript again. `adopt` starts
    # it past what the timeout report already showed the caller.
    stdout_read_chars: int = 0
    stderr_read_chars: int = 0
    # Whether a delta read has already happened. The first one on a fresh handle
    # counts what it brought without pointing at a read that never happened;
    # `adopt` starts this True, because the timeout report was that read.
    read_seen: bool = False
    # Whether a `poll` has already reported the exit, and whether the live
    # context has announced it. Either way the ending is no longer news, so the
    # live context does not announce it a second time.
    ending_seen: bool = False
    ending_announced: bool = False


class _ShellBackgroundRegistry:
    """Process-lifetime registry of background shell tasks keyed by handle.

    A web chat session only sees the handles it started: `poll`, `collect`
    and `kill` report another session's handle as unknown. Handles started
    outside a web run (an empty owner) and callers with an empty session stay
    reachable, so the CLI is unaffected.
    """

    def __init__(self) -> None:
        self._procs: dict[str, _BackgroundProcess] = {}

    async def start(
        self,
        command: str,
        cwd: str,
        description: str,
        shell: str = "",
        dangerously_skip_sandbox: bool = False,
    ) -> str:
        resolved_shell, shell_flag = resolve_shell(shell)
        effective_cwd = cwd or os.getcwd()
        # No PID discovery here: the process is a handle, not a command whose
        # children are being reported. The wrapper only records the stages of
        # the last pipeline, so an exit code of 0 does not hide a failed stage.
        wrapped, stage_file = prepare_command(
            command, False, resolved_shell, can_track_stages(shell_flag)
        )
        try:
            # Raises SandboxUnavailableError in fallback="deny" mode.
            argv, sandbox_note = create_sandboxed_argv(
                [
                    resolved_shell,
                    shell_flag,
                    with_shell_prelude(resolved_shell, wrapped),
                ],
                get_effective_sandbox_policy(),
                skip=dangerously_skip_sandbox,
            )
            # Own process group; DEVNULL stdin prevents hangs on stdin reads.
            proc = await asyncio.create_subprocess_exec(
                *create_yielding_argv(argv),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                stdin=asyncio.subprocess.DEVNULL,
                cwd=effective_cwd,
                start_new_session=True,
                limit=_PIPE_LIMIT,
            )
        except BaseException:
            cleanup_temp_file(stage_file)
            raise
        bp = _BackgroundProcess(
            process=proc,
            pid_file=stage_file or "",
            description=description or command,
            owner_session_id=get_current_chat_session_id(),
            ui=get_current_ui(),
            description_given=bool(description),
        )
        if sandbox_note:
            bp.stderr_cap.feed(f"{sandbox_note}\n")
        return self._register(bp)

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
        bp = _BackgroundProcess(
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
        bp = self._procs.get(handle)
        if bp is None or _is_foreign_session(bp):
            return _unknown_handle_message(handle)
        if bp.returncode is None and wait > 0:
            capped = min(wait, CFG.LLM_BACKGROUND_WAIT_MAX)
            bp.waiters += 1
            try:
                ending = await wait_for_ending(
                    set(bp.tasks), capped, _queued_message_wait(bp)
                )
            finally:
                bp.waiters -= 1
            # A process that exited as the cut or the message landed is
            # reported, not waited on: `poll` consumes the handle of a finished
            # process. Anything else is news the user brought, and the notice
            # names the call that picks the wait up again.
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
        bp = self._procs.get(handle)
        if bp is None or _is_foreign_session(bp):
            return _unknown_handle_message(handle)
        # The exit is news once: the live context skips a process whose exit a
        # poll has already reported, so the same ending is not given twice.
        if bp.returncode is not None:
            bp.ending_seen = True
        lines = [f"Process: {bp.description}", f"Status: {_status_line(bp)}"]
        lines.extend(_output_lines(bp, full))
        truncation_note = _truncation_note(bp.stdout_cap, bp.stderr_cap)
        if truncation_note:
            lines.append(truncation_note)
        lines.extend(self._ending_lines(handle, bp))
        return "\n".join(lines)

    def summary(self, session_id: str | None = None) -> "list[BackgroundProcessRow]":
        """A read-only view of the handles this registry holds.

        Unlike `poll`, this never retires an entry: asking what is running is
        not the consumption that releases a handle. *session_id* filters to one
        owner — a live-context line must not name another chat's processes.
        """
        now = time.monotonic()
        rows: "list[BackgroundProcessRow]" = []
        for handle, bp in self._procs.items():
            if session_id is not None and bp.owner_session_id != session_id:
                continue
            rows.append(
                {
                    "handle": handle,
                    "description": bp.description,
                    "returncode": bp.returncode,
                    "seconds": max(now - bp.started_at, 0.0),
                }
            )
        return rows

    def has_live_process(self, session_id: str | None = None) -> bool:
        """Whether a handle this session owns is still running.

        `summary` answers with rows; this answers the one question a caller asks
        before it decides anything: a command still running is a result nobody
        has yet, not a turn that failed to produce one.
        """
        for bp in self._procs.values():
            if session_id is not None and bp.owner_session_id != session_id:
                continue
            if _is_still_running(bp):
                return True
        return False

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
            if (
                bp.returncode is None
                or _is_still_running(bp)
                or bp.ending_seen
                or bp.ending_announced
            ):
                continue
            if session_id is not None and bp.owner_session_id != session_id:
                continue
            bp.ending_announced = True
            rows.append(
                {
                    "handle": handle,
                    "returncode": bp.returncode,
                    "seconds": max(now - bp.started_at, 0.0),
                    "output_tail": _output_tail(bp),
                }
            )
        return rows

    async def kill(self, handle: str) -> str:
        bp = self._procs.get(handle)
        if bp is None or _is_foreign_session(bp):
            return _unknown_handle_message(handle)
        if not _is_still_running(bp):
            return (
                f"Process '{handle}' has already exited (code {bp.process.returncode})."
            )
        bp.stop_requested = True
        await _stop_process(bp)
        self._procs.pop(handle, None)
        _remove_pid_file(bp.pid_file)
        return f"Killed process '{handle}'."

    async def cancel_all(self) -> None:
        """Kill and reap every background process, so none outlives the event loop."""
        for bp in list(self._procs.values()):
            bp.stop_requested = True
            await _stop_process(bp)
            _remove_pid_file(bp.pid_file)
        self._procs.clear()

    async def cancel_for_session(self, session_id: str) -> None:
        """Kill every background process owned by *session_id*.

        *session_id* is `ChatSessionManager`'s unique key, not a display name.
        """
        for handle, bp in list(self._procs.items()):
            if bp.owner_session_id != session_id:
                continue
            bp.stop_requested = True
            await _stop_process(bp)
            self._procs.pop(handle, None)
            _remove_pid_file(bp.pid_file)

    def force_kill_all(self) -> None:
        """Synchronously SIGKILL any running background process.

        Loop-free `atexit` backstop, for when the event loop is already closed.
        Never raises.
        """
        for bp in list(self._procs.values()):
            if bp.process.returncode is not None:
                _remove_pid_file(bp.pid_file)
                continue
            try:
                kill_pid(bp.process.pid, print_method=CFG.LOGGER.debug)
            except Exception:  # noqa: BLE001 - atexit backstop, must never raise
                pass
            _remove_pid_file(bp.pid_file)
        self._procs.clear()

    def _register(self, bp: _BackgroundProcess) -> str:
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

    def _arm_deadline(self, handle: str, bp: _BackgroundProcess) -> None:
        seconds = CFG.LLM_SHELL_TIMEOUT_BACKGROUND_SECONDS
        if seconds <= 0:
            return
        loop = asyncio.get_running_loop()
        bp.deadline = loop.call_later(seconds, self._expire, handle)

    def _expire(self, handle: str) -> None:
        """Stop an adopted process that has used up its time in the background.

        What still owes the deadline a stop is not the shell on its own: the
        exit code is recorded the moment the shell exits, while a child it left
        running keeps the pipes — and the work — open. `_is_still_running`
        answers for both.

        The entry stays registered and says why, so a poll that arrives after
        the kill explains itself instead of reporting an unknown handle.
        """
        bp = self._procs.get(handle)
        if bp is None or not _is_still_running(bp):
            return
        bp.deadline = None
        # Recorded here, before the stop reaches the process: on Windows the
        # killed process's own exit wakes the session through `_wait_exit`,
        # which would otherwise report a finish. On POSIX the same exit is the
        # signal, so the sign alone happens to say the same thing.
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
        await _stop_process(bp)
        # `_stop_process` cancels the wait task, so the exit code it would have
        # recorded is set here; a poll after the kill must not read "running".
        bp.returncode = bp.process.returncode
        # Nobody asked for this stop: it is the end of the time the process was
        # given, which the session should hear like any other ending.
        self._wake_session(handle, bp)

    async def _read_pipe(
        self, handle: str, stream: asyncio.StreamReader | None, name: str
    ) -> None:
        """Feed *stream* line by line into the handle's `name` capture."""
        while stream and not stream.at_eof():
            try:
                line = await stream.readline()
            except ValueError:
                # A single line past `_PIPE_LIMIT`. `readline` has already
                # discarded its first `_PIPE_LIMIT` bytes, and every later
                # `readline` would raise again, so report it once and then keep
                # reading in bounded chunks. A reader that stops here leaves
                # the child writing into a full pipe: it never exits, and the
                # exit `MonitorProcess(wait)` waits for never comes.
                notice = (
                    f"\n[{name} truncated: a single line exceeded the "
                    f"{_PIPE_LIMIT}-byte pipe read limit; its first "
                    f"{_PIPE_LIMIT} bytes were dropped, and the rest of the "
                    "stream was still read]\n"
                )
                self._feed_text(handle, name, notice)
                await self._drain_pipe(handle, name, stream)
                return
            if not line:
                break
            self._feed(handle, name, line)
        if stream:
            remaining = await stream.read()
            if remaining:
                self._feed(handle, name, remaining)

    async def _drain_pipe(
        self, handle: str, name: str, stream: asyncio.StreamReader
    ) -> None:
        """Read *stream* to EOF in bounded chunks after an over-limit line.

        The capture's own retention and spill budgets bound what is kept; this
        only has to keep the pipe moving until the child exits, so an over-limit
        line costs the start of that line, not the process. A multibyte
        character can straddle a chunk boundary, so the chunks are decoded
        incrementally instead of one `decode()` each.
        """
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        while True:
            chunk = await stream.read(_DRAIN_CHUNK_SIZE)
            if not chunk:
                tail = decoder.decode(b"", final=True)
                if tail:
                    self._feed_text(handle, name, tail)
                return
            self._feed_text(handle, name, decoder.decode(chunk))

    def _feed(self, handle: str, name: str, data: bytes) -> None:
        self._feed_text(handle, name, data.decode(errors="replace"))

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
        if bp is not None:
            bp.returncode = rc
            # The exit can be heard before the last of the output has been read.
            # `poll` calls a process finished only once every task is done, and a
            # wake-up that arrived earlier would send the model to a result that
            # still says "poll once more" with nothing to announce the rest. So
            # the session is told when the readers are done too.
            readers = [t for t in bp.tasks if t is not asyncio.current_task()]
            if readers:
                await asyncio.wait(readers)
            # The wrapper wrote the stages before it exited, and the file goes
            # next: this is the only moment both are true.
            bp.pipe_stages = collect_pipe_statuses(bp.pid_file)
            self._wake_session(handle, bp)
            _remove_pid_file(bp.pid_file)

    def _wake_session(self, handle: str, bp: _BackgroundProcess) -> None:
        """Tell the session that started *bp* that it ended, once.

        The process ending is the only moment its result exists, and a session
        with nobody typing would otherwise not look until the next message. The
        message goes through the UI's own queue: a running turn reads it at its
        next model request, an idle session takes a turn of its own, and the
        UI's limit on consecutive wake-ups applies to it like any other.

        Skipped when the ending is already known to whoever would read it: the
        stop was asked for, the handle was consumed by a poll, or a
        `MonitorProcess(wait=...)` is blocked on it. It carries the handle and
        the exit code and never the output, which can hold a token and is the
        model's to read with `MonitorProcess`.
        """
        if not CFG.LLM_BACKGROUND_WAKE_ENABLED or bp.ui is None:
            return
        if bp.stop_requested or bp.waiters > 0 or self._procs.get(handle) is not bp:
            return
        if bp.wake_sent:
            return
        bp.wake_sent = True
        # Named only when the caller wrote the description: without one it is the
        # command line, which can carry a token, and this lands in the transcript.
        named = (
            f": {bp.description.replace(chr(10), ' ')[:80]}"
            if bp.description_given and bp.description
            else ""
        )
        message = (
            f"[Background process {handle} {_ending_words(bp)}{named}. "
            f"MonitorProcess(handle='{handle}') reads its output.]"
        )
        try:
            bp.ui.input.submit_message(message, BACKGROUND_INPUT)
            bp.wake_message = message
        except (RuntimeError, OSError) as e:
            # A UI that is closing or a loop that is gone: the exit is still in
            # the next turn's live context, so this costs the nudge, not the result.
            CFG.LOGGER.debug(f"Could not wake the session for {handle}: {e}")

    def _ending_lines(self, handle: str, bp: "_BackgroundProcess") -> list[str]:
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
        self._withdraw_wake(bp)
        _release_process(bp)
        self._procs.pop(handle, None)
        return ["The handle has been consumed — the process has finished."]

    def _withdraw_wake(self, bp: _BackgroundProcess) -> None:
        """Take back the wake-up *bp* queued, if it is still waiting.

        Consuming the handle is the model reading the ending, so a wake-up still
        in the queue would start a turn about something already handled, and
        point it at a handle that no longer exists. One already delivered is
        beyond recall and is left alone.
        """
        if not bp.wake_message or bp.ui is None:
            return
        message, bp.wake_message = bp.wake_message, ""
        try:
            bp.ui.input.withdraw_message(message, BACKGROUND_INPUT)
        except (RuntimeError, OSError) as e:
            CFG.LOGGER.debug(f"Could not withdraw a wake-up: {e}")


_registry = _ShellBackgroundRegistry()
atexit.register(_registry.force_kill_all)


def get_shell_background_registry() -> _ShellBackgroundRegistry:
    return _registry


register_in_flight_checker(
    "shell_background",
    lambda: get_shell_background_registry().has_live_process(
        get_current_chat_session_id()
    ),
)


def _unknown_handle_message(handle: str) -> str:
    return (
        f"Unknown handle '{handle}'. "
        "[SYSTEM SUGGESTION]: start a process with Shell "
        "(background=True); a finished handle is consumed by the poll "
        "that reports its exit."
    )


def _is_foreign_session(bp: _BackgroundProcess) -> bool:
    """Whether *bp* belongs to another web chat session than this caller's.

    A handle started outside a web run has an empty owner, and a caller with
    no current chat session has an empty id: neither is refused, which keeps
    CLI and empty-session behavior. Two non-empty, different ids are two web
    sessions, and one must not read or kill the other's process.
    """
    current_session_id = get_current_chat_session_id()
    return (
        bool(bp.owner_session_id)
        and bool(current_session_id)
        and bp.owner_session_id != current_session_id
    )


def _is_still_running(bp: _BackgroundProcess) -> bool:
    """Whether anything *bp* took on may still be working.

    The shell's exit code stops being the whole answer once it is recorded the
    moment the shell exits: a child that outlived the shell holds the pipes
    open, so the readers are still going until it lets go. `poll` calls a
    handle finished on the same two facts, which keeps the deadline and the
    report from disagreeing about what is running.
    """
    return bp.process.returncode is None or any(not task.done() for task in bp.tasks)


async def _stop_process(bp: _BackgroundProcess) -> None:
    """Stop what is left of *bp*'s process tree, then release it.

    `terminate_process` returns at once when nothing is left to signal, so this
    is also where a child that outlived its shell is stopped: the group the
    shell led is the only name that child still has.
    """
    await terminate_process(
        bp.process,
        CFG.LLM_SHELL_KILL_WAIT_TIMEOUT / 1000,
        print_method=CFG.LOGGER.warning,
    )
    _release_process(bp)


def _release_process(bp: _BackgroundProcess) -> None:
    """Cancel the reader/wait tasks and close the subprocess transport.

    Closing the transport while the loop is alive avoids CPython < 3.13's
    ``BaseSubprocessTransport.__del__`` raising "Event loop is closed"
    (gh-114177). Captures are closed but not discarded: the poll that
    triggered this may have just reported their spill paths.
    """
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


def _ending_words(bp: "_BackgroundProcess") -> str:
    """How the process ended, in the one line the wake-up carries.

    A negative code is a signal, and a deadline stop is this registry's own
    kill: either way something ended the process before it produced a result.
    Saying "finished" over that sends the reopened turn looking for a result
    that was never produced. The sign alone is not enough — Windows reports a
    killed process with a positive code — so the deadline records its own stop.
    """
    ended_on_its_own = (
        bp.returncode is not None and bp.returncode >= 0 and not bp.deadline_stopped
    )
    if ended_on_its_own:
        return f"finished (exit {_exit_with_note(bp)})"
    return f"was stopped (exit {bp.returncode})"


def _exit_with_note(bp: "_BackgroundProcess") -> str:
    """The exit code, with the words for a failed pipe stage a 0 would hide."""
    note = failed_pipe_stage_note(bp.returncode, bp.pipe_stages)
    return f"{bp.returncode}; {note}" if note else f"{bp.returncode}"


def _queued_message_wait(bp: "_BackgroundProcess"):
    """The session's next typed message, as something the wait can watch.

    A message reaches a running turn only at its next model request, and a
    blocked wait is the one call that reaches none: without this trigger the
    user's words sit in the queue until the wait's ceiling. A process started
    with no UI has no session to hear from.
    """
    if bp.ui is None:
        return None
    return bp.ui.input.wait_for_queued_message()


def _remove_pid_file(path: str) -> None:
    """Remove an adopted command's PID file once its wrapper has written it."""
    if not path:
        return
    try:
        os.remove(path)
    except FileNotFoundError:
        pass
    except OSError as e:
        CFG.LOGGER.debug(f"Could not remove the adopted PID file: {e}")
