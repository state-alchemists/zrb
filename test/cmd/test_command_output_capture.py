"""What `run_command` keeps, prints and counts while output streams past.

Two things bound a child's output, and each is a single comparison away from
the wrong behaviour:

- `CFG.CMD_BUFFER_LIMIT` bounds the line still being *printed*, so a child that
  never prints a newline cannot grow the live buffer without end;
- `max_output_line` bounds how many *trailing* lines the result retains, and a
  line is one line however long it is.

A wrong comparison here is not cosmetic. Splitting a line that merely reaches
the bound puts a newline in `result.output` that the command never printed, and
a cap that miscounts tells the user about lines that were never dropped. So
each test sits on its boundary rather than safely inside it.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from zrb.cmd.cmd_result import CmdResult
from zrb.cmd.command import run_command
from zrb.config.config import CFG

# What the reader asks for at a time, so a longer line arrives in pieces.
_READ_SIZE = 65536
_LONG_LINE = "x" * 250000


def _as_read(line: str) -> list[bytes]:
    """The chunks `_read_streams` hands over for *line*."""
    return [
        line[index : index + _READ_SIZE].encode()
        for index in range(0, len(line), _READ_SIZE)
    ]


def _stream(*chunks: bytes) -> MagicMock:
    """A reader that yields *chunks* and then reports end-of-file."""
    stream = MagicMock()
    stream.read = AsyncMock(side_effect=[*chunks, b""])
    return stream


async def _run(
    *stdout_chunks: bytes, stderr: bytes = b"", **kwargs
) -> tuple[CmdResult, list[str]]:
    """Run one fake child that reads out these chunks, and then exits."""
    process = MagicMock()
    process.pid = 999
    process.returncode = 0
    process.stdout = _stream(*stdout_chunks)
    process.stderr = _stream(stderr)
    process.wait = AsyncMock(return_value=0)
    printed: list[str] = []
    with patch(
        "zrb.cmd.command.asyncio.create_subprocess_exec",
        new=AsyncMock(return_value=process),
    ):
        result, return_code = await run_command(
            ["irrelevant"], print_method=printed.append, **kwargs
        )
    assert return_code == 0
    return result, printed


@pytest.mark.asyncio
async def test_a_line_of_exactly_the_bound_is_kept_and_nothing_is_cut(monkeypatch):
    """The bound is the most a line keeps, so a line of exactly that fits.

    The line reaches the bound in one chunk and ends there: it stays one line,
    whole, and the run has nothing to report.
    """
    monkeypatch.setattr(CFG, "CMD_BUFFER_LIMIT", 10)

    result, printed = await _run(b"a" * 10 + b"\n")

    assert result.output == "a" * 10
    assert not any("truncated" in message for message in printed)


@pytest.mark.asyncio
async def test_a_chunk_holding_two_lines_is_printed_line_by_line():
    """Live output is what makes a long command bearable: each complete line
    goes out as it arrives, not in one lump once the stream ends."""
    result, printed = await _run(b"one\ntwo\n")

    assert printed == ["one", "two"]
    assert result.output == "one\ntwo"


@pytest.mark.asyncio
async def test_a_partial_character_at_the_end_is_flushed_not_dropped():
    """A stream may end mid-character; the bytes already decoded would vanish
    with it, so the final decode reports them as the replacement character."""
    result, _ = await _run(b"caf\xc3")

    assert result.output == "caf\ufffd"


@pytest.mark.asyncio
async def test_the_cap_keeps_the_last_lines_and_counts_what_it_dropped():
    """The cap evicts from the front, and the notice says how many went."""
    result, printed = await _run(b"a\nb\nc\n", max_output_line=2)

    assert result.output == "b\nc"
    assert any(
        "dropped 1 stdout line(s), keeping the last 2" in message for message in printed
    )


@pytest.mark.asyncio
async def test_a_cap_of_zero_keeps_every_line_and_reports_nothing():
    """Zero is the documented way to keep everything, so it never drops a line
    and never prints the notice that would tell the user it had."""
    result, printed = await _run(b"a\nb\nc\n", max_output_line=0)

    assert result.output == "a\nb\nc"
    assert not any("dropped" in message for message in printed)


@pytest.mark.asyncio
async def test_a_line_longer_than_the_bound_is_cut_and_says_so(monkeypatch):
    """A line the child did not end is one line, so it is cut, not split.

    A separator between the pieces would be a character the command never
    printed, which puts the result one byte off what `json.loads` or a base64
    decode expects. The bound still has to bound something, so the line keeps
    its first `CFG.CMD_BUFFER_LIMIT` characters and the run reports the cut.
    """
    monkeypatch.setattr(CFG, "CMD_BUFFER_LIMIT", 10)

    result, printed = await _run(*_as_read(_LONG_LINE))

    assert result.output == _LONG_LINE[:10]
    assert "\n" not in result.output
    assert any(
        "truncated 1 stdout line(s) longer than 10 characters" in message
        for message in printed
    )
    assert any("ZRB_CMD_BUFFER_LIMIT" in message for message in printed)


@pytest.mark.asyncio
async def test_a_long_line_is_not_counted_as_a_dropped_line(monkeypatch):
    """The cap counts lines, so one line in four pieces is still one line.

    With room for a single line, the pieces used to fill the cap and push each
    other out, so a command that printed one line was reported as having lost
    one. A line cut for length is reported as cut, which is a different fact.
    """
    monkeypatch.setattr(CFG, "CMD_BUFFER_LIMIT", 10)

    result, printed = await _run(*_as_read(_LONG_LINE), max_output_line=1)

    assert not any("dropped" in message for message in printed)
    assert result.output == _LONG_LINE[:10]


@pytest.mark.asyncio
async def test_every_long_line_is_counted_once(monkeypatch):
    """Two lines over the bound are two cuts, not one per read chunk."""
    monkeypatch.setattr(CFG, "CMD_BUFFER_LIMIT", 10)

    result, printed = await _run(*_as_read("1234567890AB\n" * 2))

    assert result.output == "1234567890\n1234567890"
    assert any("truncated 2 stdout line(s)" in message for message in printed)
