"""Echo tracking for queued messages in the default `UI`.

A queued message is echoed into the transcript when it is typed. `UIMessageEcho`
remembers where that echo landed, so an edit can splice the new text in place and
a delete can take the line out, and registers the echo as a re-renderable block
so a resize re-wraps it.
"""

from __future__ import annotations

import weakref
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any

from zrb.llm.presentation.ui.base.message_queue import EchoSpan, QueuedMessage
from zrb.llm.presentation.ui.base.user_echo import should_render_user_markdown

if TYPE_CHECKING:
    from zrb.llm.presentation.ui.default.ui import UI


@dataclass
class RenderedEcho:
    """The source of a queued message's echo block.

    `header` is the `\n💬 10:00 >> ` prefix and `text` the message as last
    drawn; `redraw_echo` re-registers the block whenever the message changes.

    `entry` is weak and only identifies the owning message: a strong
    reference would pin the `QueuedMessage` (attachments, run coroutine) for
    as long as the never-pruned block lives. A dead referent matches nothing.

    `rendered` is what `render_echo` last produced, i.e. exactly what the
    buffer holds at the block's offsets. `_refresh_span` compares
    against it, catching a block that drifted onto another message with the
    same header.
    """

    header: str
    text: str
    entry: "weakref.ReferenceType[QueuedMessage]"
    rendered: str = ""


class UIMessageEcho:
    """Records, rewrites and removes queued-message echoes in the output buffer."""

    def __init__(self, ui: "UI") -> None:
        self._ui = ui

    def track_rendered_echo(self, entry: QueuedMessage, header: str) -> None:
        """Record the span of an echo whose body was rendered as Markdown.

        `echo_user_message` writes such an echo in two pieces — the header
        verbatim, then the body through the Markdown renderer, which registers a
        re-renderable block for the body alone — and returns no echo text for
        it, so `track_echo_span` has nothing to match. This widens that block to
        the whole echo, header and trailing newline included, and registers the
        echo as its block: an edit or a delivered marker can then splice it, and
        a resize still re-renders the body exactly once.

        A heuristic, but a guarded one: the block is only taken over when
        re-rendering reproduces the written line, so a mismatch (a buffered
        write, a text the renderer would lay out differently) leaves the body
        block with its own renderer rather than risking a corrupted transcript.
        """
        text = self._ui.output_text
        block = self._find_body_block(entry.text.strip())
        if block is None:
            return
        start, end = block[0] - len(header), block[1] + 1
        if start < 0 or end > len(text) or not text[end - 1 : end] == "\n":
            return
        echo = text[start:end]
        source = self._create_source(entry)
        if self.render_echo(source, self._ui.output_field_width) != echo:
            return
        self._ui.rendered_blocks.remove(block)
        self._ui.set_rendered_block(start, end, source, self.render_echo)
        entry.echo_spans[self._ui] = EchoSpan(start=start, end=end, text=echo)

    def track_echo_span(self, entry: QueuedMessage, echo: str) -> None:
        """Record where `echo` landed so an edit can rewrite it in place.

        Spans are keyed by this UI and recorded only when the line reached the
        buffer verbatim; the writer may append a separator newline.
        """
        text = self._ui.output_text
        if not (text.endswith(echo) or text.endswith(echo + "\n")):
            return
        index = text.rfind(echo)
        if index < 0:
            return
        entry.echo_spans[self._ui] = EchoSpan(
            start=index,
            end=index + len(echo),
            text=echo,
        )
        # Register as a block only if re-rendering reproduces the written line:
        # the writer and this decide Markdown from slightly different text.
        source = self._create_source(entry)
        if self.render_echo(source, self._ui.output_field_width) == echo:
            self._ui.set_rendered_block(
                index, index + len(echo), source, self.render_echo
            )

    def redraw_echo(self, entry: QueuedMessage) -> str | None:
        """Splice `entry`'s echo back into the output buffer at its current text.

        Markdown vs. plain is re-decided from `entry.text` each time. Returns
        the rewritten echo, or ``None`` when no valid span can be redrawn.
        """
        span = self._get_valid_span(entry)
        if span is None:
            return None
        source = self._create_source(entry)
        echo = self.render_echo(source, self._ui.output_field_width)
        if not self._ui.replace_output_span(span.start, span.end, echo):
            return None
        # Re-register so the block keeps tracking (and re-wrapping) the echo.
        self._ui.set_rendered_block(
            span.start, span.start + len(echo), source, self.render_echo
        )
        entry.echo_spans[self._ui] = EchoSpan(
            start=span.start,
            end=span.start + len(echo),
            text=echo,
        )
        return echo

    def remove_echo(self, entry: QueuedMessage) -> None:
        """Take `entry`'s echoed line out of this UI's output buffer.

        A stale span is left alone rather than risking transcript corruption. A
        sub-agent view uses `_get_parked_span` because the main transcript is
        behind the view.
        """
        span = self._get_valid_span(entry)
        if span is None:
            span = self._get_parked_span(entry)
        if span is None:
            return
        block = self._get_block(entry)
        if block is not None:
            self._ui.rendered_blocks.remove(block)
        entry.echo_spans.pop(self._ui, None)
        self._ui.replace_output_span(span.start, span.end, "")

    def render_echo(self, source: RenderedEcho, width: int | None) -> str:
        """Render a queued message's whole echo — header, body, separator.

        As the block's re-render hook it must reproduce the whole spliced
        region. Records the result on `source` on every call, re-wraps
        included.
        """
        source.rendered = f"{source.header}{self._render_body(source.text, width)}\n"
        return source.rendered

    def _find_body_block(self, body: str) -> "list[Any] | None":
        for candidate in reversed(self._ui.rendered_blocks):
            if candidate[2] == body:
                return candidate
        return None

    def _get_valid_span(self, entry: QueuedMessage) -> EchoSpan | None:
        """The echo span still safe to splice for this UI, or ``None``.

        The span is re-read off its tracked block, then pruned if it lies past
        the buffer or no longer holds the echoed line (a block-less echo whose
        offsets nothing kept current, or a rewound transcript).
        """
        if getattr(self._ui, "viewing_agent_id", None) is not None:
            # The main transcript is parked behind a sub-agent view; the span
            # is kept, since it is still correct for the text that returns.
            return None
        text = self._ui.output_text
        span = self._refresh_span(entry, text)
        if span is None:
            return None
        if span.end > len(text):
            del entry.echo_spans[self._ui]
            return None
        if span.text and text[span.start : span.end] != span.text:
            # A block-less echo the transcript shifted under. The edit still
            # takes effect; only the on-screen echo is left as is.
            del entry.echo_spans[self._ui]
            return None
        return span

    def _get_parked_span(self, entry: QueuedMessage) -> EchoSpan | None:
        """`entry`'s span within the parked main transcript, or ``None``.

        The view-aware half of `remove_echo`: re-read the same way, but validated
        against the parked text, so the offsets stay correct for the transcript
        that returns. ``None`` when no main transcript is parked (the pane holds
        the main text, and `_get_valid_span` is the right reader) or the parked
        text no longer holds the echoed line.
        """
        parked = self._get_parked_main_text()
        if parked is None:
            return None
        return self._refresh_span(entry, parked)

    def _get_parked_main_text(self) -> str | None:
        """The main transcript parked behind a sub-agent view, if one is up.

        ``None`` while the pane holds the main transcript itself, where the echo
        offsets index `output_text` directly. During a view the offsets address
        the *parked* text — what `UIOutput._get_main_text` returns, and what
        `replace_output_span` therefore writes — so a splice validated against it
        lands where the echo belongs for when the view closes.
        """
        if getattr(self._ui, "viewing_agent_id", None) is None:
            return None
        return getattr(self._ui, "saved_main_output", None)

    def _refresh_span(self, entry: QueuedMessage, text: str) -> EchoSpan | None:
        """This UI's recorded span for `entry`, re-read off its tracked block.

        `text` is this UI's output or the main transcript parked behind a
        sub-agent view. Falls back to the stored span when there is no block.
        """
        span = entry.echo_spans.get(self._ui)
        if span is None:
            return None
        block = self._get_block(entry)
        if block is None:
            return span
        start, end = block[0], block[1]
        if text[start:end] != block[2].rendered:
            # The buffer was replaced or rewound under the block: drop both
            # the span and the block, which would corrupt the next re-wrap.
            self._ui.rendered_blocks.remove(block)
            del entry.echo_spans[self._ui]
            return None
        span = EchoSpan(start=start, end=end, text=text[start:end])
        entry.echo_spans[self._ui] = span
        return span

    def _get_block(self, entry: QueuedMessage) -> "list[Any] | None":
        """The `rendered_blocks` record holding `entry`'s echo, or None.

        A linear scan by weakref identity: an index keyed on the entry would
        keep every queued message alive. Runs only on an edit or merge.
        """
        for block in self._ui.rendered_blocks:
            source = block[2]
            if isinstance(source, RenderedEcho) and source.entry() is entry:
                return block
        return None

    def _create_source(self, entry: QueuedMessage) -> RenderedEcho:
        marker = entry.echo_marker or "💬"
        timestamp = entry.echo_timestamp or datetime.now().strftime("%H:%M")
        return RenderedEcho(
            header=f"\n{marker} {timestamp} >> ",
            text=entry.text,
            entry=weakref.ref(entry),
        )

    def _render_body(self, text: str, width: int | None) -> str:
        """Render a queued message's echo body at `width`.

        Markdown when `text` carries a construct, the stripped line otherwise
        — the same rule `echo_user_message` applies to the first echo.
        """
        if should_render_user_markdown(text):
            return self._ui.render_markdown(text, width)
        return text.strip()
