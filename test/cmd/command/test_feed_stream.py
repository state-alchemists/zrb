"""Splitting a chunk into lines costs one pass, however many lines it holds."""

import time
from collections import deque

from zrb.cmd.command.stream import _feed_stream, _StreamState


class _UncapturedState(_StreamState):
    "A state whose capture costs nothing, so only the line splitting is timed."

    def capture(self, text: str) -> None:
        pass


def _feed(*chunks: bytes, state: _StreamState | None = None) -> list[str]:
    printed: list[str] = []
    state = state or _StreamState(0)
    for chunk in chunks:
        _feed_stream(
            state,
            chunk,
            lambda line, **_kwargs: printed.append(line),
            deque(),
        )
    return printed


def test_lines_split_on_every_kind_of_break():
    assert _feed(b"a\nb\r\nc\rd") == ["a", "b", "c"]


def test_a_line_split_across_chunks_is_joined():
    assert _feed(b"hel", b"lo\nwor", b"ld\n") == ["hello", "world"]


def test_blank_lines_are_not_printed():
    assert _feed(b"a\n\n\r\nb\n") == ["a", "b"]


def test_a_chunk_of_many_line_breaks_is_split_in_linear_time():
    # Blank lines are not printed and capture is stubbed, so this times the
    # splitting alone: a re-slice of the buffer per break copies O(n^2) bytes.
    breaks = 400_000
    chunk = b"\n" * breaks + b"tail\n"
    start = time.perf_counter()

    printed = _feed(chunk, state=_UncapturedState(0))

    elapsed = time.perf_counter() - start
    assert printed == ["tail"]
    assert elapsed < 1.0
