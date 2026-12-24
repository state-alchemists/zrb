"""Live-streamed transcript blocks and indentation layout constants."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Literal, NamedTuple

PrintKind = Literal[
    "text", "streaming", "progress", "tool_call", "usage", "thinking", "todo_progress"
]

TEXT_BLOCK_LABEL = "💬 Response"
"""What a text block folds into, and the header `settle_text_block` keeps above
its prose: the same words, whether the block is closed or left readable."""

EVENT_INDENT = "  "
"""One streamed event's indentation: the two spaces a block's first line sits at,
with the icon after them. `StreamEventHandler` repeats it once per
`indent_level`, one by default."""

CONTINUATION_PAD = "   "
"""Spaces a block's wrapped lines add past the event indentation.

The first line carries the prefix and the icon; every later line sits this much
further in, so a wrapped paragraph reads as one paragraph under its icon. A
settled block's prose keeps the same column, which is why `_settle_text` hands
the prefix to the UI alongside the text."""

DEFAULT_STREAM_INDENTATION = f"{EVENT_INDENT}{CONTINUATION_PAD}"
"""The column a run's prose sits in before any run has reported one of its own.

`EVENT_INDENT` plus `CONTINUATION_PAD` is where a default run's wrapped prose
lines land, so it is where the transcript starts: a resumed session replays its
stored answers before any live run has called `set_stream_indentation`, and a
replayed answer rendered at the margin would sit five columns left of the one a
live turn put there. A run that reports its own column still overrides this."""


def icon_indentation(column: str) -> str:
    """Where a block's icon sits, given the column its prose wraps at.

    The two differ by exactly one `CONTINUATION_PAD`: a streamed block's first
    line carries the event indentation and the icon, and every later line adds
    the pad. A settled block's marker takes the icon's place, so it starts there
    rather than at the margin — a header painted flush left jumps left at the
    moment the block settles, which is the prose the reader was reading.

    A column that does not end in the pad is a UI that chose its own layout;
    there the marker keeps the margin rather than inventing a column the stream
    never used.
    """
    if column.endswith(CONTINUATION_PAD):
        return column[: -len(CONTINUATION_PAD)]
    return ""


DEFAULT_ICON_INDENTATION = icon_indentation(DEFAULT_STREAM_INDENTATION)
"""Where a block's icon sits before any run has reported a column of its own:
one continuation pad left of `DEFAULT_STREAM_INDENTATION`."""


class StreamedBlock:
    """One live-streamed block: the model's thinking, or a stretch of its
    prose. `StreamEventHandler` holds one of each.

    `kind` is the `print_fn` kind of every chunk; `label` heads the collapsed
    placeholder line.

    A block can be open and then end in only two ways. `close` collapses it
    into that placeholder — for thinking always, and for text when the run
    ends, since `BaseUI.stream_ai_response` renders the final answer itself.
    `settle` ends it leaving its prose on screen, which is what a text block
    interrupted by a tool call wants.
    """

    def __init__(
        self,
        kind: PrintKind,
        label: str,
        on_start: Callable[[], None] | None,
        on_collapse: Callable[[str, str], None] | None,
        format_content: Callable[[str, bool], str],
        print_fn: Callable[[str, str], Any],
    ):
        self._kind: PrintKind = kind
        self._label = label
        self._on_start = on_start
        self._on_collapse = on_collapse
        self._format_content = format_content
        self._print_fn = print_fn
        self._open = False
        self._open_prefix = ""
        self._full_chunks: list[str] = []
        self._source_chunks: list[str] = []

    @property
    def is_open(self) -> bool:
        return self._open

    def open(self, prefix: str) -> None:
        """Start a block whose collapsed line will begin with `prefix`."""
        if self._on_start is not None:
            self._on_start()
        self._open = True
        self._open_prefix = prefix
        self._full_chunks = []
        self._source_chunks = []

    def stream(
        self, raw: str, preserve_leading_newline: bool, source: str | None = None
    ) -> None:
        """Format, accumulate, and print one chunk of the block.

        Accumulated here rather than re-read from the rendered buffer, where
        `\\r` handling may have erased part of a line.

        `source` is this chunk's own text without the screen decoration `raw`
        carries — the indentation and the leading icon. `settle` hands it to a
        markdown renderer, which would read that indentation as code. It
        defaults to `raw`, correct for a caller that prints the text undecorated.
        """
        formatted = self._format_content(raw, preserve_leading_newline)
        if self._on_collapse is not None:
            self._full_chunks.append(formatted)
        self._source_chunks.append(raw if source is None else source)
        self._print_fn(formatted, self._kind)

    def close(self) -> None:
        """Collapse the just-finished block, if one was open.

        For the final-text block this collapses only the raw streamed copy;
        `BaseUI.stream_ai_response` appends the rendered one.
        """
        content = self._end()
        if content is not None:
            self._collapse(content)

    def settle(self) -> str:
        """End the block without collapsing it, returning its text.

        The caller puts a rendering of that text where the streamed copy was,
        so prose written before a tool call stays readable. A block whose
        source is blank — an empty text part — collapses instead: there is no
        prose to keep, and a bare icon on a line of its own reads worse than
        the hint it collapsed into.
        """
        content = self._end()
        if content is None:
            return ""
        if content.source.strip():
            return content.source
        self._collapse(content)
        return ""

    def _end(self) -> _BlockContent | None:
        """Release the block's state, returning what it accumulated."""
        if not self._open:
            return None
        self._open = False
        full, self._full_chunks = "".join(self._full_chunks), []
        source, self._source_chunks = "".join(self._source_chunks), []
        return _BlockContent(full, source)

    def _collapse(self, content: _BlockContent) -> None:
        if self._on_collapse is None:
            return
        # Some providers return only an opaque reasoning signature; the
        # count shows an empty block as such rather than as a bug.
        char_count = len(content.full.strip())
        # No trailing "\n": whatever prints next supplies its own leading one.
        label = (
            f"{self._label} ({char_count} chars)"
            if char_count
            else f"{self._label} (empty)"
        )
        collapsed = self._format_content(f"{self._open_prefix}{label}", True)
        self._on_collapse(collapsed, content.full)


class _BlockContent(NamedTuple):
    """What a block accumulated: the screen text it printed, plus the
    undecorated source of that text."""

    full: str
    source: str
