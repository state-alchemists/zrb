"""Reading, printing and capturing a command's stdout and stderr."""

import asyncio
import codecs
import re
from collections import deque
from collections.abc import Callable

from zrb.config.config import CFG

_NON_EMPTY_LINE = re.compile(r"[^\r\n]+")


class CommandOutput:
    """Read both pipes of a running command, printing as the output arrives.

    `max_output_line` / `max_error_line` cap how many *trailing* lines the
    result retains; a non-positive value keeps every line. `max_display_line`
    caps the live display, which is returned line-joined.
    """

    def __init__(
        self,
        stdout_stream: asyncio.StreamReader,
        stderr_stream: asyncio.StreamReader,
        print_method: Callable[..., None],
        max_output_line: int,
        max_error_line: int,
        max_display_line: int,
    ) -> None:
        self._print_method = print_method
        self._display_lines: deque[str] = deque(
            maxlen=max_display_line if max_display_line > 0 else None
        )
        self._states = {
            "stdout": _StreamState(max_output_line),
            "stderr": _StreamState(max_error_line),
        }
        self._reader = asyncio.ensure_future(
            _read_streams(
                stdout_stream,
                stderr_stream,
                self._states,
                print_method,
                self._display_lines,
            )
        )

    @property
    def reader(self) -> "asyncio.Task[None]":
        """The task reading both pipes; waiting on it drains them."""
        return self._reader

    def get_stdout(self) -> str:
        """The captured stdout, like `$(...)`."""
        return self._states["stdout"].get_captured()

    def get_stderr(self) -> str:
        """The captured stderr, like `$(...)`."""
        return self._states["stderr"].get_captured()

    def get_display(self) -> str:
        """The last `max_display_line` printed lines, joined for the caller."""
        return "\r\n".join(self._display_lines)

    def report_loss(self) -> None:
        """Say what the capture lost, once the run is over: a cut line, a dropped one."""
        _report_capture_loss(self._states, self._print_method)


class _StreamState:
    """Decode/line-buffer state for one subprocess stream.

    `max_line` is how many trailing lines to retain; non-positive keeps all
    (`maxlen=None`, since `deque(maxlen=0)` discards every append).
    """

    def __init__(self, max_line: int) -> None:
        self.max_line = max_line
        self.decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self.buffer = ""
        self.captured: deque[str] = deque(maxlen=max_line if max_line > 0 else None)
        self.dropped = 0
        # The line still arriving, one piece per chunk. Held apart from
        # `captured` so that a line with no `\n` costs an append per chunk
        # instead of a copy of everything read so far, and joined only when
        # the line ends: a piece carries no separator of its own.
        self.line_pieces: list[str] = []
        self.line_length = 0
        # A line cut for length is reported once, however many chunks it took.
        self.line_cut = False
        self.truncated = 0

    def capture(self, text: str) -> None:
        """Keep *text* verbatim, split into lines on `\\n` only."""
        parts = text.split("\n")
        # Every piece but the last ends a line; the last one carries on.
        for part in parts[:-1]:
            self._keep(part)
            self.capture_line()
        if parts[-1]:
            self._keep(parts[-1])

    def capture_line(self) -> None:
        """Finish the line arriving, however many pieces it took."""
        if self.max_line > 0 and len(self.captured) == self.max_line:
            self.dropped += 1
        self.captured.append("".join(self.line_pieces))
        self.line_pieces.clear()
        self.line_length = 0
        self.line_cut = False

    def get_captured(self) -> str:
        """The captured text with trailing newlines removed, like `$(...)`."""
        return "\n".join(self.captured).rstrip("\n")

    def _keep(self, piece: str) -> None:
        """Hold the piece up to the bound, counting what does not fit.

        `CFG.CMD_BUFFER_LIMIT` bounds the line printed live above; it bounds
        one kept line here too, so a child that never prints a newline cannot
        grow the result without end.
        """
        room = CFG.CMD_BUFFER_LIMIT - self.line_length
        kept = piece[:room] if room > 0 else ""
        if len(kept) < len(piece) and not self.line_cut:
            self.line_cut = True
            self.truncated += 1
        if kept:
            self.line_pieces.append(kept)
            self.line_length += len(kept)


async def _read_streams(
    stdout_stream: asyncio.StreamReader,
    stderr_stream: asyncio.StreamReader,
    states: "dict[str, _StreamState]",
    print_method: Callable[..., None],
    display_queue: deque[str],
) -> None:
    """Read stdout and stderr from one multiplexed loop into *states*.

    One loop keeps interleaved output close to write order. Raw `read()`
    shows `\r`-driven progress live and cannot raise on an over-limit chunk;
    a line with no `\r`/`\n` is force-flushed past `CFG.CMD_BUFFER_LIMIT`.
    On cancel, each partial last line is flushed.
    """
    streams = {"stdout": stdout_stream, "stderr": stderr_stream}
    pending = {
        name: asyncio.ensure_future(stream.read(65536))
        for name, stream in streams.items()
    }
    try:
        while pending:
            done, _ = await asyncio.wait(
                pending.values(), return_when=asyncio.FIRST_COMPLETED
            )
            for name in list(pending.keys()):
                if pending[name] not in done:
                    continue
                chunk = _resolve_chunk(pending.pop(name))
                if not chunk:
                    _finalize_stream(states[name], print_method, display_queue)
                    continue
                _feed_stream(states[name], chunk, print_method, display_queue)
                pending[name] = asyncio.ensure_future(streams[name].read(65536))
    finally:
        for name, future in pending.items():
            future.cancel()
            _finalize_stream(states[name], print_method, display_queue)


def _resolve_chunk(future: "asyncio.Future[bytes]") -> bytes:
    try:
        return future.result()
    except Exception:
        return b""


def _emit_line(
    line: str,
    print_method: Callable[..., None],
    display_queue: deque[str],
) -> None:
    clean_part = line.rstrip()
    if not clean_part:
        return
    try:
        print_method(clean_part, end="\r\n")
    except Exception:
        print_method(clean_part)
    display_queue.append(clean_part)


def _feed_stream(
    state: _StreamState,
    chunk: bytes,
    print_method: Callable[..., None],
    display_queue: deque[str],
) -> None:
    text = state.decoder.decode(chunk)
    state.capture(text)
    state.buffer += text
    split_at = max(state.buffer.rfind("\n"), state.buffer.rfind("\r"))
    if split_at != -1:
        complete = state.buffer[:split_at]
        state.buffer = state.buffer[split_at + 1 :]
        for line in _NON_EMPTY_LINE.findall(complete):
            _emit_line(line, print_method, display_queue)
    if len(state.buffer) > CFG.CMD_BUFFER_LIMIT:
        _emit_line(state.buffer, print_method, display_queue)
        state.buffer = ""


def _finalize_stream(
    state: _StreamState,
    print_method: Callable[..., None],
    display_queue: deque[str],
) -> None:
    text = state.decoder.decode(b"", final=True)
    state.capture(text)
    if state.line_pieces:
        state.capture_line()
    state.buffer += text
    _emit_line(state.buffer, print_method, display_queue)


def _report_capture_loss(
    states: "dict[str, _StreamState]",
    print_method: Callable[..., None],
) -> None:
    """Say what the capture lost, once the run is over: a cut line, a dropped one.

    They are different facts, so they are different notices: a line cut for
    length is still in the result, shortened; a dropped line is gone.
    """
    for stream, keyword in (
        ("stdout", "max_output_line"),
        ("stderr", "max_error_line"),
    ):
        state = states[stream]
        if state.truncated > 0:
            print_method(
                f"[{CFG.ROOT_GROUP_NAME}] truncated {state.truncated} {stream} "
                f"line(s) longer than {CFG.CMD_BUFFER_LIMIT} characters, keeping "
                f"the first of each. Raise {CFG.ENV_PREFIX}_CMD_BUFFER_LIMIT to "
                "keep more."
            )
        if state.dropped > 0:
            print_method(
                f"[{CFG.ROOT_GROUP_NAME}] dropped {state.dropped} {stream} line(s), "
                f"keeping the last {state.max_line}. Pass {keyword}=0 to "
                "keep every line."
            )
