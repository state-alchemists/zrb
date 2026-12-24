"""Starting a shell with piped output, and reading those pipes to the end."""

import asyncio
import codecs
from collections.abc import Callable

from zrb.cmd.command import create_yielding_argv
from zrb.util.cli.ansi import IncrementalAnsiStripper, strip_ansi

#: asyncio's default 64KB `StreamReader` limit makes `readline()` raise on a
#: single long line (minified JS, one-line JSON logs). 8MB line ceiling; a line
#: past it is reported as truncated and the stream is drained on.
PIPE_LIMIT = 8 * 1024 * 1024

#: Bytes read per `read()` once a line has overrun `PIPE_LIMIT`.
DRAIN_CHUNK_SIZE = 64 * 1024


async def start_piped_process(
    argv: list[str], cwd: str
) -> "asyncio.subprocess.Process":
    """Start *argv* in its own process group with piped output and closed stdin."""
    # Its own session/process group (setsid; ignored on Windows) lets
    # `pgrep -g` and kill reach the whole tree, and survives the sandbox
    # wrappers, which exec in place. DEVNULL stdin fails a stdin read fast.
    return await asyncio.create_subprocess_exec(
        *create_yielding_argv(argv),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        stdin=asyncio.subprocess.DEVNULL,
        cwd=cwd,
        start_new_session=True,
        limit=PIPE_LIMIT,
    )


async def read_stream(
    stream: asyncio.StreamReader | None,
    name: str,
    feed: Callable[[str], None],
    strip_ansi_codes: bool = False,
) -> None:
    """Read *stream* to EOF, handing each decoded line to *feed*.

    A single line past `PIPE_LIMIT` is reported as one truncation notice for
    *name*, and the rest of the stream is read in chunks instead.
    """
    if not stream:
        return
    while True:
        try:
            line = await stream.readline()
        except ValueError:
            # `readline` has already discarded the over-limit line's first
            # `PIPE_LIMIT` bytes, and every later call would raise again, so
            # report it once and then keep reading: a reader that stops here
            # leaves the child writing into a full pipe, and it never exits.
            feed(_create_over_limit_notice(name))
            await _drain_stream(stream, feed, strip_ansi_codes)
            return
        if not line:
            return
        text = line.decode(errors="replace")
        if text:
            feed(strip_ansi(text) if strip_ansi_codes else text)


def _create_over_limit_notice(name: str) -> str:
    return (
        f"\n[{name} truncated: a single line exceeded the "
        f"{PIPE_LIMIT}-byte pipe read limit; its first "
        f"{PIPE_LIMIT} bytes were dropped, and the rest of the "
        "stream was still read]\n"
    )


async def _drain_stream(
    stream: asyncio.StreamReader,
    feed: Callable[[str], None],
    strip_ansi_codes: bool,
) -> None:
    """Read *stream* to EOF in bounded chunks after an over-limit line.

    The capture's own retention and spill budgets bound what is kept; this only
    has to keep the pipe moving until the child exits, so an over-limit line
    costs the start of that line, not the process. A multibyte character can
    straddle a chunk boundary, so the chunks are decoded incrementally instead
    of one `decode()` each.
    """
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    stripper = IncrementalAnsiStripper() if strip_ansi_codes else None
    while True:
        chunk = await stream.read(DRAIN_CHUNK_SIZE)
        at_eof = not chunk
        text = decoder.decode(chunk, final=at_eof)
        if stripper is not None:
            text = stripper.feed(text) + (stripper.flush() if at_eof else "")
        if text:
            feed(text)
        if at_eof:
            return
