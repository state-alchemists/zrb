"""Transcript output rendering for the default `UI`.

Owns the read-only transcript buffer, oversized-transcript trimming, stream
column indentation, tracked markdown/toggle/collapsible blocks, and resize-time
rewrapping. Chrome bars and panels live in `output_chrome.py`.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, TextIO

from zrb.config.config import CFG
from zrb.llm.contracts.shared.output_chunk import (
    CollapsibleBlockSource,
    merge_into_block,
)
from zrb.llm.contracts.shared.tracked_spans import TrackedSpans
from zrb.llm.contracts.util.stream_response import (
    DEFAULT_ICON_INDENTATION,
    DEFAULT_STREAM_INDENTATION,
    TEXT_BLOCK_LABEL,
    icon_indentation,
)
from zrb.llm.presentation.ui.default.app.application import redraw_floor_seconds
from zrb.llm.presentation.ui.default.app.follow import OutputFollow
from zrb.llm.presentation.ui.default.output_chrome import (  # noqa: F401 — re-exported for callers importing from default.output
    UIOutputChrome,
    format_elapsed,
)
from zrb.util.cli.help_panel import render_help_panel
from zrb.util.cli.markdown import render_markdown
from zrb.util.cli.style import stylize_muted
from zrb.util.cli.terminal import get_terminal_size

if TYPE_CHECKING:
    from collections.abc import Callable
    from typing import Any

    from prompt_toolkit.formatted_text import AnyFormattedText

    from zrb.llm.presentation.ui.default.ui import UI

logger = logging.getLogger(__name__)

# The least `LLM_UI_TRANSCRIPT_MAX_CHARS` may ask for. Under it a single long
# reply would trim the pane on every chunk.
_MIN_TRIM_CHARS = 10_000
# One frame at 60 Hz: the least a coalesced repaint waits, whatever the setting.
_COALESCE_SECONDS = 0.016


class UIOutput:
    """Manages the transcript pane and delegates layout chrome for the default UI."""

    def __init__(self, ui: "UI") -> None:
        self._ui = ui
        self._chrome = UIOutputChrome(ui)
        self.output_follow = OutputFollow()
        self.stream_indentation = DEFAULT_STREAM_INDENTATION
        self.icon_indentation = DEFAULT_ICON_INDENTATION
        self._spans = TrackedSpans(
            get_text=self._get_main_text,
            set_text=self._set_main_text,
            get_blocks=lambda: self._ui.rendered_blocks,
            register_block=self._register_collapsed_block,
            append=self._append_progress_line,
        )

    @property
    def is_thinking(self) -> bool:
        """Whether the assistant is currently producing a response."""
        return self._ui.is_thinking

    @is_thinking.setter
    def is_thinking(self, value: bool) -> None:
        self._ui.is_thinking = value

    @property
    def output_text(self) -> str:
        """Get the current text in the output field."""
        return self.output_field.text

    @property
    def output_field(self) -> Any:
        """The prompt-toolkit output-field widget."""
        return self._ui.output_field

    @property
    def input_field(self) -> Any:
        """The prompt-toolkit input-field widget."""
        return self._ui.input_field

    @property
    def output_field_width(self) -> int | None:
        """Get the output field width.

        Prefers the running application's output size over `get_terminal_size`
        because `GlobalStreamCapture` redirects fds 1/2 to a pipe.
        """
        columns = None
        app = self._ui.application if self._ui.is_application_built else None
        if app is not None:
            try:
                columns = app.output.get_size().columns
            except Exception:
                columns = None
        if columns is None:
            try:
                columns = get_terminal_size().columns
            except Exception:
                return None
        width = columns - 4
        return width if width >= 10 else None

    def append_to_output(
        self,
        *values: object,
        sep: str = " ",
        end: str = "\n",
        file: TextIO | None = None,
        flush: bool = False,
        kind: str = "text",
    ):
        content = sep.join([str(value) for value in values]) + end

        # Hold main-agent output while a confirmation prompt is active during
        # streaming so tokens do not interleave with the prompt.
        if self._ui.confirmation.current is not None and self._ui.is_thinking:
            self._ui.confirmation.output_buffer.append((content, kind))
            self.schedule_invalidate()
            return

        if kind not in ("text", "todo_progress"):
            content = stylize_muted(content)

        current_text = self._get_main_text()
        new_text, rebase_from = merge_into_block(
            current_text, content, self._spans.open_block, kind
        )
        if rebase_from >= 0:
            self._spans.rebase(rebase_from, len(new_text) - len(current_text))

        new_text, cut, marker = self._trim_oversized_text(new_text)

        # While viewing a sub-agent, route main-transcript appends into the
        # parked snapshot rather than overwriting the viewed pane.
        if self._get_parked_main_output() is not None:
            self._set_main_text(new_text)
            self.output_follow.record_parked_append()
            return
        self._show_appended_text(new_text, cut, marker)

    def set_output_text(self, text: str) -> None:
        # lazy: heavy third-party
        from zrb.llm.presentation.ui.default.output_document import TranscriptDocument

        # Deliberately untrimmed: sub-agent views also write here, and tracked
        # spans index the main transcript rather than the viewed buffer.
        buffer = self._ui.output_field.buffer
        follows_tail = buffer.cursor_position >= len(buffer.text)
        cursor = len(text) if follows_tail else min(buffer.cursor_position, len(text))
        buffer.set_document(TranscriptDocument(text, cursor), bypass_readonly=True)
        self.schedule_invalidate()

    def reset_transcript(self) -> None:
        """Empty the pane: the text, the folds on it, and every tracked offset.

        Leaves a sub-agent view first: the pane that empties is the one on
        screen, and the parked main transcript it returns to goes with it.
        """
        # A pane showing a sub-agent goes back to the main transcript first, so
        # it is the visible pane that empties and the notice that follows lands
        # where it can be read.
        self._ui.exit_agent_view()
        self._spans.reset()
        self._ui.rendered_blocks.clear()
        self._set_main_text("")

    def schedule_invalidate(self):
        if self._ui.pending_invalidate:
            return
        self._ui.pending_invalidate = True

        async def _do_invalidate():
            # The transcript's only repaint path (its buffer does not invalidate
            # on its own): one per floor interval however many chunks landed.
            await asyncio.sleep(max(_COALESCE_SECONDS, redraw_floor_seconds()))
            self._ui.pending_invalidate = False
            self._ui.display.invalidate_ui()

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            self._ui.pending_invalidate = False
            self._ui.display.invalidate_ui()
            return
        self._ui.invalidate_task = loop.create_task(_do_invalidate())

    def append_markdown(self, markdown_text: str) -> None:
        """Append rendered markdown, remembering the source."""
        self.append_rendered(markdown_text, self._render_markdown_block)

    def render_markdown(self, markdown_text: str, width: int | None = None) -> str:
        """Render `markdown_text` at `width`, defaulting to the output width."""
        if width is None:
            width = self.output_field_width
        return self._render_markdown_block(markdown_text, width)

    def print_help(self) -> None:
        """Append the help panel as a resize-time re-renderable block."""
        self.append_rendered(self._ui.get_help_panel(), render_help_panel)

    def append_rendered(
        self, source: Any, renderer: "Callable[[Any, int | None], str]"
    ) -> None:
        """Append output with its source and renderer for resize-time re-rendering."""
        rendered = renderer(source, self.output_field_width)
        start = len(self._get_main_text())
        self.append_to_output(rendered, end="")
        end = len(self._get_main_text())
        self.append_to_output("")
        # Only track spans that landed verbatim (buffered confirmations skip insertion).
        if end - start == len(rendered):
            self.set_rendered_block(start, end, source, renderer)

    def set_rendered_block(
        self,
        start: int,
        end: int,
        source: Any,
        renderer: "Callable[[Any, int | None], str]",
    ) -> None:
        """Record a re-renderable block, preserving order and removing overlaps."""
        blocks = self._ui.rendered_blocks
        blocks[:] = [block for block in blocks if block[0] >= end or block[1] <= start]
        for index, block in enumerate(blocks):
            if block[0] >= end:
                blocks.insert(index, [start, end, source, renderer])
                return
        blocks.append([start, end, source, renderer])

    def append_toggle_block(self, collapsed: str, full: str) -> None:
        """Append a tool-call/result line that can later be expanded in place."""
        if collapsed == full:
            self.append_to_output(collapsed, end="")
            return
        source = CollapsibleBlockSource(stylize_muted(collapsed), stylize_muted(full))
        self.append_rendered(source, _render_collapsible_block)

    def mark_thinking_block_start(self) -> None:
        """Record where a live-streamed thinking block begins in the buffer."""
        self._spans.mark_block_start("thinking")

    def collapse_thinking_block(self, collapsed: str, full: str) -> bool:
        """Collapse the thinking block opened by `mark_thinking_block_start`."""
        return self._spans.collapse_block(collapsed, full)

    def mark_text_block_start(self) -> None:
        """Record where the live-streamed final-text response begins."""
        self._spans.mark_block_start("streaming")

    def collapse_text_block(self, collapsed: str, full: str) -> bool:
        """Collapse the final-text block opened by `mark_text_block_start`."""
        return self._spans.collapse_block(collapsed, full)

    def set_stream_indentation(self, indent: str) -> None:
        """Remember the column the run's streamed lines wrap at."""
        self.stream_indentation = indent
        self.icon_indentation = icon_indentation(indent)

    def append_answer(self, markdown_text: str) -> None:
        """Append the turn's answer at the column the run streams at."""
        self.append_rendered(markdown_text, self._render_at_column)

    def settle_text_block(self, source: str) -> None:
        """Render an intermediate text block's prose under its own marker."""
        rendered = self._render_at_column(source, self.output_field_width)
        count = len(source.strip())
        label = (
            f"{TEXT_BLOCK_LABEL} ({count} chars)"
            if count
            else f"{TEXT_BLOCK_LABEL} (empty)"
        )
        marker = f"{self.icon_indentation}{label}"
        # Single registration: `set_rendered_block` drops overlapping spans.
        self._spans.settle_expandable_block(
            marker, f"{stylize_muted(marker)}\n{rendered}"
        )

    def update_shell_output(self, key: str, text: str) -> None:
        """Grow or replace `key`'s live shell-output line with accumulated `text`."""
        self._spans.update_shell_output(key, text)

    def finish_shell_output(self, key: str, collapsed: str, full: str) -> bool:
        """Collapse `key`'s live shell line into a Ctrl+O-expandable block."""
        return self._spans.finish_shell_output(key, collapsed, full)

    def update_tool_prepare(self, key: str, text: str) -> None:
        """Print, update, or erase `key`'s live tool-prepare line."""
        self._spans.update_tool_prepare(key, text)

    def toggle_collapsible_block_at_cursor(self) -> bool:
        """Expand or collapse the collapsible block at or before the output cursor."""
        try:
            offset = self._ui.output_field.buffer.cursor_position
        except Exception:
            return False
        return self._spans.toggle_at(offset)

    def rewrap_output(self) -> None:
        """Re-render tracked blocks at the current width when the width changes."""
        width = self.output_field_width
        if width == self._ui.rendered_width:
            return
        self._ui.rendered_width = width
        if not self._ui.rendered_blocks:
            return
        # Walk last block first so each splice leaves earlier offsets valid.
        text = self._get_main_text()
        for block in reversed(self._ui.rendered_blocks):
            start, end = block[0], block[1]
            rendered = block[3](block[2], width)
            text = text[:start] + rendered + text[end:]
            self._spans.shift(end, len(rendered) - (end - start))
            block[0], block[1] = start, start + len(rendered)
        self._set_main_text(text)

    def replace_output_span(self, start: int, end: int, replacement: str) -> bool:
        """Replace `text[start:end]` in the output buffer and rebase tracked spans."""
        return self._spans.replace(start, end, replacement)

    def get_info_bar_text(self) -> "AnyFormattedText":
        """Render the info bar above the transcript."""
        return self._chrome.get_info_bar_text()

    def get_agent_activity_text(self) -> "AnyFormattedText":
        """Render the running sub-agent activity panel."""
        return self._chrome.get_agent_activity_text()

    def get_queued_messages_text(self) -> "AnyFormattedText":
        """Render the queued-messages panel above the input."""
        return self._chrome.get_queued_messages_text()

    def get_status_bar_text(self) -> "AnyFormattedText":
        """Render the status bar below the transcript."""
        return self._chrome.get_status_bar_text()

    def get_badge_bar_text(self) -> "AnyFormattedText":
        """Render the feature badge bar above the status bar."""
        return self._chrome.get_badge_bar_text()

    def _get_main_text(self) -> str:
        parked = self._get_parked_main_output()
        return self.output_text if parked is None else parked

    def _set_main_text(self, text: str) -> None:
        if self._get_parked_main_output() is None:
            self.set_output_text(text)
            return
        self._ui.saved_main_output = text
        self.schedule_invalidate()

    def _get_parked_main_output(self) -> str | None:
        if getattr(self._ui, "viewing_agent_id", None) is None:
            return None
        return getattr(self._ui, "saved_main_output", None)

    def _trim_oversized_text(self, text: str) -> tuple[str, int, int]:
        """Drop the oldest half of a transcript past `LLM_UI_TRANSCRIPT_MAX_CHARS`.

        Every append re-sets the document, so the ceiling keeps repaints
        bounded. Returns `(trimmed_text, cut_offset, marker_length)` with zeroes
        when no trim occurred.
        """
        if len(text) <= max(_MIN_TRIM_CHARS, CFG.LLM_UI_TRANSCRIPT_MAX_CHARS):
            return text, 0, 0
        cut = text.find("\n", len(text) // 2)
        cut = len(text) // 2 if cut == -1 else cut + 1
        marker = _create_trim_marker(text[:cut])
        self._remove_rendered_blocks_before(cut)
        self._spans.forget_before(cut, len(marker) - cut)
        return marker + text[cut:], cut, len(marker)

    def _remove_rendered_blocks_before(self, cut: int) -> None:
        self._ui.rendered_blocks[:] = [
            block for block in self._ui.rendered_blocks if block[0] >= cut
        ]

    def _show_appended_text(self, new_text: str, cut: int = 0, marker: int = 0) -> None:
        # lazy: heavy third-party
        from zrb.llm.presentation.ui.default.output_document import TranscriptDocument

        should_scroll_to_end = self._is_cursor_at_last_line(self._ui.output_field.text)
        # Capture follow state before the buffer grows for the refresh loop.
        self.output_follow.record_append(should_scroll_to_end)
        new_cursor_position = self._get_next_cursor_position(
            len(new_text), should_scroll_to_end, cut, marker
        )
        self._ui.output_field.buffer.set_document(
            TranscriptDocument(new_text, new_cursor_position), bypass_readonly=True
        )
        self.schedule_invalidate()

    def _is_cursor_at_last_line(self, current_text: str) -> bool:
        try:
            cursor = self._ui.output_field.buffer.cursor_position
            # Check raw text directly; `cursor_position_row` scans O(buffer).
            return current_text.find("\n", cursor) == -1
        except Exception:
            return True

    def _get_next_cursor_position(
        self, new_length: int, should_scroll_to_end: bool, cut: int, marker: int
    ) -> int:
        if should_scroll_to_end:
            return new_length
        cursor = self._ui.output_field.buffer.cursor_position
        if cut:
            cursor = cursor + (marker - cut) if cursor >= cut else marker
        return min(max(0, cursor), new_length)

    def _render_at_column(self, source: str, width: int | None) -> str:
        """Render *source* narrowed by and indented to `stream_indentation`."""
        indent = self.stream_indentation
        return _indent_non_blank_lines(
            self._render_markdown_block(
                source, _get_narrowed_width(width, len(indent))
            ),
            indent,
        )

    def _render_markdown_block(self, markdown_text: str, width: int | None) -> str:
        return render_markdown(
            markdown_text, width=width, theme=self._ui.markdown_theme
        )

    def _register_collapsed_block(
        self, start: int, end: int, source: CollapsibleBlockSource
    ) -> None:
        self.set_rendered_block(start, end, source, _render_collapsible_block)

    def _append_progress_line(self, text: str) -> None:
        self.append_to_output(text, end="", kind="progress")


def _create_trim_marker(removed: str) -> str:
    """Format the summary line replacing a trimmed transcript head."""
    lines = removed.count("\n") + (1 if removed and not removed.endswith("\n") else 0)
    return (
        f"… {lines:,} earlier {'line' if lines == 1 else 'lines'} trimmed from "
        "this pane; /load re-reads the conversation from history\n"
    )


def _render_collapsible_block(source: CollapsibleBlockSource, width: int | None) -> str:
    return source.full if source.expanded else source.collapsed


def _get_narrowed_width(width: int | None, indent: int) -> int | None:
    """Subtract `indent` from `width`, clamping at 1 when width is known."""
    if width is None or not indent:
        return width
    return max(1, width - indent)


def _indent_non_blank_lines(text: str, prefix: str) -> str:
    """Prefix every non-blank line with `prefix`, keeping blank lines empty."""
    if not prefix:
        return text
    return "\n".join(
        f"{prefix}{line}" if line.strip() else line for line in text.split("\n")
    )
