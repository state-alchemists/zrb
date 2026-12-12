"""Output rendering for the default `UI`.

Carries the logic for appending text to the read-only output buffer
(`append_to_output`) and rendering the info / status bars. Kept separate
from `llm/presentation/ui/default/ui.py` so the prompt-toolkit Application setup stays focused.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING, TextIO, cast

from zrb.config.config import CFG
from zrb.llm.capabilities.approval.judge_state import (
    is_shell_judge_auto_approve_enabled_for,
    is_shell_judge_enabled_for,
)
from zrb.llm.capabilities.sandbox.state import is_sandbox_enabled_for
from zrb.llm.contracts.shared.agent_activity import agent_activity_registry
from zrb.llm.contracts.shared.ambient_state import get_session_ownership_key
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
from zrb.llm.presentation.ui.base.paint_timing import paint_timing
from zrb.llm.presentation.ui.default.app.follow import OutputFollow
from zrb.util.cli.help_panel import render_help_panel
from zrb.util.cli.markdown import render_markdown
from zrb.util.cli.style import stylize_muted
from zrb.util.cli.terminal import get_terminal_size
from zrb.util.truncate import truncate_display

if TYPE_CHECKING:
    from collections.abc import Callable
    from typing import Any

    from prompt_toolkit.formatted_text import AnyFormattedText

    from zrb.llm.presentation.ui.default.ui import UI

logger = logging.getLogger(__name__)

# Short labels + styles for the status-bar Shift+Tab mode badge. Keys match
# `BaseUIModelCommands.current_cycle_mode()` (cycle members plus the off-cycle
# yolo/custom states).
_MODE_STATUS_LABELS = {
    "normal": "normal",
    "accept_edits": "accept-edits",
    "plan": "plan",
    "yolo": "yolo",
    "custom": "custom-yolo",
}

# The queued-message panel: how many waiting messages it lists before
# summarizing the rest, and how much of one message's first line it shows.
_MAX_QUEUED_LINES = 5
_QUEUED_LINE_CHARS = 60

# A safety valve, not a working limit. Every appended chunk re-sets the whole
# document, so a repaint costs the length of the transcript, and a real session
# renders to tens of kilobytes (the largest measured is 77 k chars over 129
# messages). A buffer past this ceiling is a defect somewhere upstream; dropping
# its oldest half keeps the pane usable instead of letting the cost grow with
# the conversation.
_OUTPUT_TRIM_CHARS = 2_000_000


def _trim_marker(removed: str) -> str:
    """The one line that stands in for a trimmed head.

    A head that ends without a newline still lost a line's worth of text — a
    long newline-free stream is one line — so the partial tail counts too,
    otherwise the marker reads "0 earlier lines" about megabytes of output.
    """
    lines = removed.count("\n") + (1 if removed and not removed.endswith("\n") else 0)
    return (
        f"… {lines:,} earlier {'line' if lines == 1 else 'lines'} trimmed from "
        "this pane; /load re-reads the conversation from history\n"
    )


def _truncate(text: str, limit: int) -> str:
    """First line of `text`, clipped to `limit` chars with an ellipsis."""
    text = text.splitlines()[0] if text else ""
    return truncate_display(text, limit)


def format_elapsed(seconds: float) -> str:
    """Format an elapsed-time count as a compact human string.

    ``45s`` under a minute, ``12m 34s`` under an hour, ``2h 5m 3s`` beyond.
    ``0s`` for zero or negative (the timer has not ticked yet).
    """
    total = max(0, int(seconds))
    if total < 60:
        return f"{total}s"
    minutes, secs = divmod(total, 60)
    if minutes < 60:
        return f"{minutes}m {secs}s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes}m {secs}s"


def _fmt_tokens(count: int) -> str:
    if count >= 1_000_000:
        return f"{count / 1_000_000:.1f}M"
    if count >= 1_000:
        return f"{count / 1_000:.1f}k"
    return str(count)


def _get_mode_status_style(mode: str) -> str:
    """Read the status-bar mode badge style from CFG per call.

    Deliberately not a module-level dict: that would bake the values in at
    import time, so a reconfiguration would need a restart.
    """
    return {
        "normal": CFG.LLM_UI_STYLE_MODE_NORMAL,
        "accept_edits": CFG.LLM_UI_STYLE_MODE_ACCEPT_EDITS,
        "plan": CFG.LLM_UI_STYLE_MODE_PLAN,
        "yolo": CFG.LLM_UI_STYLE_MODE_YOLO,
        "custom": CFG.LLM_UI_STYLE_MODE_CUSTOM,
    }.get(mode, "")


def _bold(style: str) -> str:
    """A fragment style with ``bold`` appended, or ``bold`` alone when empty."""
    return f"{style} bold" if style else "bold"


def _center_line(fragments: list, total_cols: int) -> list:
    """Horizontally center *fragments* over *total_cols* columns."""
    # lazy: heavy third-party
    from prompt_toolkit.formatted_text.utils import fragment_list_width

    visible_width = fragment_list_width(fragments)
    padding = max(0, (total_cols - visible_width) // 2)
    trailing = max(0, total_cols - visible_width - padding)
    return [("", " " * padding), *fragments, ("", " " * trailing)]


def _render_collapsible_block(
    source: "CollapsibleBlockSource", width: int | None
) -> str:
    return source.full if source.expanded else source.collapsed


class UIOutput:
    """Renders the output field, info bar, and status bar for the default UI."""

    def __init__(self, ui: "UI") -> None:
        self._ui = ui
        # Whether the transcript keeps up with the newest line. It lives beside
        # the append path that reads it, and the refresh loop asks the UI for it.
        self.output_follow = OutputFollow()
        # Not the margin: a transcript that starts at column 0 has no live run to
        # learn the layout from, and history replay renders through the same
        # column rule a live turn uses — see `DEFAULT_STREAM_INDENTATION`.
        self.stream_indentation = DEFAULT_STREAM_INDENTATION
        # The icon's column, one pad left of the prose: a settled block's marker
        # takes the icon's place, so this is where its header has to start.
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

    def _get_main_text(self) -> str:
        """Transcript indexed by tracked offsets, parked during a sub-agent view."""
        parked = self._parked_main_output()
        return self.output_text if parked is None else parked

    def _set_main_text(self, text: str) -> None:
        if self._parked_main_output() is None:
            self.set_output_text(text)
            return
        self._ui.saved_main_output = text
        self.schedule_invalidate()

    def _parked_main_output(self) -> str | None:
        if getattr(self._ui, "viewing_agent_id", None) is None:
            return None
        return getattr(self._ui, "saved_main_output", None)

    @property
    def output_field(self) -> Any:
        """The prompt-toolkit output-field widget."""
        return self._ui.output_field

    @property
    def input_field(self) -> Any:
        """The prompt-toolkit input-field widget."""
        return self._ui.input_field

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

        # Buffer main-agent output while a confirmation is pending during
        # streaming, so the confirmation prompt is not interleaved with tokens.
        if self._ui.confirmation.current is not None and self._ui.is_thinking:
            self._ui.confirmation.output_buffer.append((content, kind))
            self.schedule_invalidate()
            return

        if kind not in ("text", "todo_progress"):
            content = stylize_muted(content)

        # Handle carriage returns (\r) for status updates. A chunk of an
        # open thinking/final-text block merges at that block's own end,
        # not the buffer tail, so a concurrent writer's line stays outside
        # it — see `merge_into_block`.
        current_text = self._get_main_text()
        new_text, rebase_from = merge_into_block(
            current_text, content, self._spans.open_block, kind
        )
        if rebase_from >= 0:
            # Absorbing the chunk rewrote the buffer before whatever a
            # concurrent writer had already put after the block, so every span
            # tracked past that point moved with it.
            self._spans.rebase(rebase_from, len(new_text) - len(current_text))

        # No Notification hook per chunk: that event means "the agent needs
        # your attention", and a subprocess per streamed chunk exhausts file
        # descriptors under a real command hook.

        new_text, cut, marker = self._trim_oversized(new_text)

        # While viewing a sub-agent the output pane shows that sub-agent's
        # buffer; main-transcript appends accumulate into the parked snapshot
        # and reappear when the user exits the view (Left).
        if self._parked_main_output() is not None:
            self._set_main_text(new_text)
            return
        self._show_appended_text(new_text, cut, marker)

    def _trim_oversized(self, text: str) -> tuple[str, int, int]:
        """Drop the oldest half of a transcript past `_OUTPUT_TRIM_CHARS`.

        Returns the text to show, the offset the head was cut at, and the
        length of the marker that replaced it — zeroes when nothing was
        trimmed. Those two numbers are what a reader's cursor is mapped
        through: everything at or past the cut slid back by their difference,
        and anything before it now sits inside the marker. Every tracked offset
        moves with the cut too, so a splice after the trim still lands on the
        characters it was recorded against; see `TrackedSpans.shift` and
        `_drop_blocks_before`.
        """
        if len(text) <= _OUTPUT_TRIM_CHARS:
            return text, 0, 0
        cut = text.find("\n", len(text) // 2)
        cut = len(text) // 2 if cut == -1 else cut + 1
        marker = _trim_marker(text[:cut])
        self._drop_blocks_before(cut)
        self._spans.forget_before(cut, len(marker) - cut)
        return marker + text[cut:], cut, len(marker)

    def _drop_blocks_before(self, cut: int) -> None:
        """Forget every rendered block that starts inside a trimmed head.

        A block the cut runs through is dropped with them: the span it was
        recorded against is no longer the span its text occupies, and a resize
        or a Ctrl+O splice through that span would rewrite the wrong chars. Its
        text stays in the buffer — only the fold and the re-render are gone.
        """
        self._ui.rendered_blocks[:] = [
            block for block in self._ui.rendered_blocks if block[0] >= cut
        ]

    def _show_appended_text(self, new_text: str, cut: int = 0, marker: int = 0) -> None:
        """Write `new_text` to the output pane, keeping the view on the tail
        when it was there.

        `cut` and `marker` are `_trim_oversized`'s two offsets: a reader
        scrolled up is holding a position in text that just lost its head, so
        their cursor moves with the rest of it, and a position before the cut
        lands on the marker.
        """
        # lazy: heavy third-party
        from prompt_toolkit.document import Document

        current_text = self._ui.output_field.text

        # The output window pins itself to the cursor, so follow-the-tail means
        # "keep the cursor on the last line"; scrolling up moves the cursor and
        # freezes the view until the user scrolls back down. Independent of
        # which pane is focused.
        #
        # "Cursor on the last line" == "no newline after the cursor", checked
        # on the raw string: document.cursor_position_row builds the line
        # index, an O(buffer) scan per streamed chunk.
        is_at_last_line = True
        try:
            cursor = self._ui.output_field.buffer.cursor_position
            is_at_last_line = current_text.find("\n", cursor) == -1
        except Exception:
            # Per-chunk render hot path; default to "at last line" if the
            # buffer isn't queryable rather than logging on every token.
            pass
        should_scroll_to_end = is_at_last_line
        # The refresh loop repaints after the text has grown, when "was
        # following" and "scrolled up" look alike; this is the answer from
        # before the growth, which is the only moment it can be read.
        self.output_follow.following = should_scroll_to_end

        if should_scroll_to_end:
            new_cursor_position = len(new_text)
        else:
            new_cursor_position = self._ui.output_field.buffer.cursor_position
            if cut:
                # The text lost its head: the reader's own offset moves with
                # the rest of it, and one before the cut lands on the marker.
                if new_cursor_position >= cut:
                    new_cursor_position += marker - cut
                else:
                    new_cursor_position = marker
        new_cursor_position = min(max(0, new_cursor_position), len(new_text))

        self._ui.output_field.buffer.set_document(
            Document(new_text, cursor_position=new_cursor_position),
            bypass_readonly=True,
        )
        self.schedule_invalidate()

    def append_markdown(self, markdown_text: str) -> None:
        """Append rendered markdown, remembering the source."""
        self.append_rendered(markdown_text, self._render_markdown_block)

    def render_markdown(self, markdown_text: str, width: int | None = None) -> str:
        """Render `markdown_text` at `width`, defaulting to the output width."""
        if width is None:
            width = self.output_field_width
        return self._render_markdown_block(markdown_text, width)

    def print_help(self) -> None:
        """Append the help panel as a re-renderable block.

        Overrides `BaseUICommands.print_help` so `/help` re-lays out on resize
        the same way the greeting panel does.
        """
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
        # Only track what landed verbatim — a pending confirmation buffers the
        # content instead of inserting it, which would make the span a lie.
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
        """Append a tool-call/result line that can later be expanded in place.

        Styling is applied once here (mirroring what `append_to_output` does
        automatically for `kind="tool_call"`) because `append_rendered`
        inserts via `append_to_output(rendered, end="")` with the default
        `kind="text"`, which skips auto-styling.
        """
        if collapsed == full:
            self.append_to_output(collapsed, end="")
            return
        source = CollapsibleBlockSource(stylize_muted(collapsed), stylize_muted(full))
        self.append_rendered(source, _render_collapsible_block)

    def mark_thinking_block_start(self) -> None:
        """Record where a live-streamed thinking block begins in the buffer.

        Called right before the model's first thinking chunk is printed, so
        `collapse_thinking_block` can later wrap exactly that span. Thinking
        streams live (unlike tool-call args/results, which are collapsed
        from the start) — this is a retroactive collapse, not a withhold.
        """
        self._spans.mark_block_start("thinking")

    def collapse_thinking_block(self, collapsed: str, full: str) -> bool:
        """Collapse the thinking block opened by `mark_thinking_block_start`.

        See `TrackedSpans.collapse_block` for the mechanics and why `full`
        must be the caller's own accumulated text rather than re-read from
        the buffer.
        """
        return self._spans.collapse_block(collapsed, full)

    def mark_text_block_start(self) -> None:
        """Record where the live-streamed final-text response begins.

        Counterpart to `mark_thinking_block_start` for the assistant's reply
        instead of its reasoning — same retroactive-collapse mechanics.
        """
        self._spans.mark_block_start("streaming")

    def collapse_text_block(self, collapsed: str, full: str) -> bool:
        """Collapse the final-text block opened by `mark_text_block_start`.

        `BaseUI.stream_ai_response` appends a markdown-rendered copy of the
        same text separately once the turn finishes; this only replaces the
        raw streamed copy so the response isn't shown twice.
        """
        return self._spans.collapse_block(collapsed, full)

    def set_stream_indentation(self, indent: str) -> None:
        """Remember the column the run's streamed lines wrap at.

        `settle_text_block` and `append_answer` put a run's prose there. The
        handler is still the source of the number; this is only where it lands,
        and it starts at the default layout's column for the runs that never
        report one — replay, before any turn has streamed.
        """
        self.stream_indentation = indent
        self.icon_indentation = icon_indentation(indent)

    def _render_at_column(self, source: str, width: int | None) -> str:
        """Render *source* so it sits in the column the run streams at.

        The one place the column rule lives, and the only reader of
        `stream_indentation`: the markdown is rendered *narrowed* by the column
        — a line rendered at the full width and indented afterwards runs past
        the field and wraps again — and then every non-blank line is prefixed
        with it. Every entry point that puts a run's prose on screen renders
        through here, so a new one cannot land at the margin by omission.
        """
        indent = self.stream_indentation
        return _indent_lines(
            self._render_markdown_block(source, _narrowed_width(width, len(indent))),
            indent,
        )

    def append_answer(self, markdown_text: str) -> None:
        """Append the turn's answer at the column the run streams at.

        The answer is what the reader keeps, so it sits where the streamed copy
        sat before collapsing into the marker above it. Re-rendered the same way
        on resize, so a wrapped line plus its indentation still fits the field.
        """
        self.append_rendered(markdown_text, self._render_at_column)

    def settle_text_block(self, source: str) -> None:
        """Render an intermediate text block's prose under its own marker.

        A text block a tool call ends is prose the assistant wrote *before*
        acting — not the turn's answer, which `collapse_text_block` takes care
        of — so nothing is hidden: the marker says how much was written, the
        prose follows on a line of its own, and Ctrl+O folds it back to the
        marker. The span is registered as a rendered block, like
        `append_markdown`'s output, so a resize re-wraps it.

        The prose sits at the run's column, so settling does not move what the
        reader was already reading; the marker takes the icon's line instead of
        carrying the icon itself, which means it starts in the icon's column —
        a header painted at the margin would jump left exactly when the block
        settled.
        """
        rendered = self._render_at_column(source, self.output_field_width)
        count = len(source.strip())
        label = (
            f"{TEXT_BLOCK_LABEL} ({count} chars)"
            if count
            else f"{TEXT_BLOCK_LABEL} (empty)"
        )
        marker = f"{self.icon_indentation}{label}"
        # One registration only: `set_rendered_block` drops overlapping spans, so
        # a separate entry for the prose would erase the fold it sits inside.
        self._spans.settle_expandable_block(
            marker, f"{stylize_muted(marker)}\n{rendered}"
        )

    def update_shell_output(self, key: str, text: str) -> None:
        """Grow or replace `key`'s own live shell-output line with `text`
        (the full accumulated stdout+stderr echo so far) — called on every
        new line while the command runs. See `TrackedSpans.update_shell_output`.
        """
        self._spans.update_shell_output(key, text)

    def finish_shell_output(self, key: str, collapsed: str, full: str) -> bool:
        """Collapse `key`'s live line (opened via `update_shell_output`)
        into `collapsed`, registering it as Ctrl+O-expandable holding
        `full`. Unlike `update_tool_prepare`'s placeholder, this needs
        `rendered_blocks` bookkeeping since the point is to let the user
        expand back to the full output.

        `full` is the caller's own accumulated echo (see
        `StreamCapture.echoed_text`), not re-read from the buffer — same
        "don't trust a `\\r`-mangled screen" contract as
        `collapse_thinking_block`.
        """
        return self._spans.finish_shell_output(key, collapsed, full)

    def update_tool_prepare(self, key: str, text: str) -> None:
        """Print or update `key`'s own "Prepare tool parameters" line.

        Passing an empty `text` erases the line and stops tracking `key`.
        Not a `CollapsibleBlockSource` / `rendered_blocks` entry: this line
        never needs Ctrl+O expansion.
        """
        self._spans.update_tool_prepare(key, text)

    def toggle_collapsible_block_at_cursor(self) -> bool:
        """Expand/collapse the collapsible block at-or-before the output
        cursor (a tool call, a tool result, or a collapsed thinking block).

        Returns whether a block was found and toggled.
        """
        try:
            offset = self._ui.output_field.buffer.cursor_position
        except Exception:
            return False
        return self._spans.toggle_at(offset)

    def _register_collapsed_block(
        self, start: int, end: int, source: CollapsibleBlockSource
    ) -> None:
        self.set_rendered_block(start, end, source, _render_collapsible_block)

    def _append_progress_line(self, text: str) -> None:
        self.append_to_output(text, end="", kind="progress")

    def rewrap_output(self) -> None:
        """Re-render tracked blocks at the current width.

        Called from the app's after-render hook; a no-op unless the terminal
        width actually changed.
        """
        width = self.output_field_width
        if width == self._ui.rendered_width:
            return
        self._ui.rendered_width = width
        if not self._ui.rendered_blocks:
            return
        # splices by recorded offsets, which assumes nothing rewrote
        # the transcript inside a tracked span (only the trailing status line
        # is ever rewritten, via \r). If that stops holding, store the rendered
        # text per block and rebuild the whole buffer from the block list.
        #
        # Last block first, so a splice never moves an unprocessed block.
        text = self._get_main_text()
        for block in reversed(self._ui.rendered_blocks):
            start, end = block[0], block[1]
            rendered = block[3](block[2], width)
            text = text[:start] + rendered + text[end:]
            self._spans.shift(end, len(rendered) - (end - start))
            block[0], block[1] = start, start + len(rendered)
        self._set_main_text(text)

    def _render_markdown_block(self, markdown_text: str, width: int | None) -> str:
        return render_markdown(
            markdown_text, width=width, theme=self._ui.markdown_theme
        )

    def replace_output_span(self, start: int, end: int, replacement: str) -> bool:
        """Replace ``text[start:end]`` in the output buffer.

        This rewrites a queued message's echoed line in place after an edit.
        Every tracked offset past the span — rendered blocks, the keyed live
        lines, the open collapsible block — shifts by the length delta; see
        `TrackedSpans.replace`. Returns ``False`` when the span no longer
        exists (the echo was confirmation-buffered or the buffer was rewritten
        since).
        """
        return self._spans.replace(start, end, replacement)

    def set_output_text(self, text: str) -> None:
        # lazy: heavy third-party
        from prompt_toolkit.document import Document

        # No trim here, deliberately. This is also how a viewed sub-agent's
        # buffer reaches the pane, and `rendered_blocks` / `_spans` index the
        # main transcript, not that buffer: trimming here would rebase the main
        # spans by another buffer's cut, and the sync that compares the pane
        # against the sub-agent's content would never settle. The ceiling lives
        # on `append_to_output`, where the text being trimmed is the text whose
        # offsets are tracked.
        buffer = self._ui.output_field.buffer
        follows_tail = buffer.cursor_position >= len(buffer.text)
        cursor = len(text) if follows_tail else min(buffer.cursor_position, len(text))
        buffer.set_document(
            Document(text, cursor_position=cursor), bypass_readonly=True
        )
        self.schedule_invalidate()

    def schedule_invalidate(self):
        if self._ui.pending_invalidate:
            return
        self._ui.pending_invalidate = True

        async def _do_invalidate():
            await asyncio.sleep(0.016)
            self._ui.pending_invalidate = False
            self._ui.display.invalidate_ui()

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            self._ui.pending_invalidate = False
            self._ui.display.invalidate_ui()
            return
        self._ui.invalidate_task = loop.create_task(_do_invalidate())

    @property
    def output_field_width(self) -> int | None:
        """Get the output field width.

        Asks the running application first: its output is a dup of the real
        stdout, while `get_terminal_size` has to probe fds 1/2 that
        `GlobalStreamCapture` redirected to a pipe (it lands on stdin, or on
        `COLUMNS`, and can disagree with what the renderer is painting).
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

    def get_info_bar_text(self) -> "AnyFormattedText":
        """Build the bar as (style, text) fragments rather than HTML.

        This lets the INFO_* knobs hold full prompt_toolkit style strings
        (e.g. "ansired bold"), consistent with every other LLM_UI_STYLE_*
        field, and avoids embedding runtime strings (model/cwd/git) into
        HTML where '<'/'&' would break markup.
        """
        model_name = self._model_name()

        # One row each: what is thinking, what it is allowed to do, which
        # conversation, and where. The switches share a row because they are
        # read together, and a model name long enough to wrap no longer pushes
        # them off the screen.
        line1 = [
            ("", " 🤖 "),
            ("bold", "Model:"),
            ("", f" {model_name} "),
        ]
        line2 = [
            ("", " 📋 "),
            ("bold", "Plan Mode:"),
            ("", " "),
            self._plan_fragment(),
            ("", " | 🤠 "),
            ("bold", "YOLO:"),
            ("", " "),
            self._yolo_fragment(),
            ("", " | 🐚 "),
            ("bold", "Sandbox:"),
            ("", " "),
            self._sandbox_fragment(),
            ("", " | 🔨 "),
            ("bold", "Judge:"),
            ("", " "),
            self._judge_fragment(),
        ]
        line3 = [
            ("", "💬 "),
            ("bold", "Session:"),
            ("", f" {self._ui.conversation_session_name} "),
            ("", " "),
        ]
        sub_agent_frag = self._sub_agent_fragment()
        if sub_agent_frag:
            line3 += sub_agent_frag
        line4 = [
            ("", " 📂 "),
            ("bold", "Dir:"),
            ("", f" {self._ui.cwd} | 🌿 "),
            ("bold", "Git:"),
            ("", f" {self._ui.git_info} "),
        ]

        total_cols = get_terminal_size().columns
        return [
            *_center_line(line1, total_cols),
            ("", "\n"),
            *_center_line(line2, total_cols),
            ("", "\n"),
            *_center_line(line3, total_cols),
            ("", "\n"),
            *_center_line(line4, total_cols),
        ]

    def _model_name(self) -> str:
        """The model label shown in the info bar."""
        model_name = "Unknown"
        if self._ui.model:
            if isinstance(self._ui.model, str):
                model_name = self._ui.model
            elif hasattr(self._ui.model, "model_name"):
                model_name = getattr(self._ui.model, "model_name")
            else:
                model_name = str(self._ui.model)
        return model_name

    def _plan_fragment(self) -> tuple:
        """The Plan-Mode on/off fragment (bold while active)."""
        if getattr(self._ui, "plan_mode_active", False):
            return (_bold(CFG.LLM_UI_STYLE_INFO_PLAN_ON), "On ")
        return (CFG.LLM_UI_STYLE_INFO_PLAN_OFF, "Off")

    def _yolo_fragment(self) -> tuple:
        """The YOLO mode fragment: on, partial (tool subset), or off."""
        _yolo = self._ui.yolo
        if _yolo is True:
            return (_bold(CFG.LLM_UI_STYLE_INFO_YOLO_ON), "ON ")
        if isinstance(_yolo, frozenset) and _yolo:
            tools_str = ",".join(sorted(_yolo))
            return (_bold(CFG.LLM_UI_STYLE_INFO_YOLO_PARTIAL), f"[{tools_str}]")
        return (CFG.LLM_UI_STYLE_INFO_YOLO_OFF, "OFF")

    def _sandbox_fragment(self) -> tuple:
        """The sandbox's in-force state, asked the way the status bar asks it.

        The same helper, so the two lines cannot disagree about a run that was
        given a policy of its own.
        """
        return self._switch_fragment(is_sandbox_enabled_for(self._ui))

    def _judge_fragment(self) -> tuple:
        """The shell judge's in-force state: `AUTO`, `On ` or `Off`.

        `AUTO` is the deployment's second grant, reachable for one run by
        `--judge auto-approve`. It takes the same red the YOLO badge uses for
        "may act without asking", because that is the claim it makes, and it
        stays on screen for the whole session rather than being said once.
        """
        if is_shell_judge_auto_approve_enabled_for(self._ui):
            return (_bold(CFG.LLM_UI_STYLE_INFO_YOLO_ON), "AUTO")
        return self._switch_fragment(is_shell_judge_enabled_for(self._ui))

    def _switch_fragment(self, is_enabled: bool) -> tuple:
        """`On ` or `Off`, in the plan-mode pair every switch on the row uses.

        The red/green pair beside it means "may act without asking", which is a
        different claim from "contained" or "judged".
        """
        if is_enabled:
            return (_bold(CFG.LLM_UI_STYLE_INFO_PLAN_ON), "On ")
        return (CFG.LLM_UI_STYLE_INFO_PLAN_OFF, "Off")

    def _sub_agent_fragment(self) -> "list | None":
        """Fragments announcing an active persona or viewed sub-agent.

        The clue that /load swapped which persona drives new messages, or
        which sub-agent's live view the output pane shows (UIAgentPicker).
        ``None`` while the main agent drives, so the bar keeps its four rows.
        """
        persona = getattr(self._ui, "persona", None)
        active_persona = None if persona is None else persona.active_subagent
        viewing_agent_id = getattr(self._ui, "viewing_agent_id", None)
        viewing_name = None
        if viewing_agent_id:
            # lazy: transitively heavy via internal — live_session.py imports
            # run_agent (zrb.llm.engine.agent.run.runner), which pulls in pydantic_ai.
            from zrb.llm.orchestration.subagent.live_session import (
                live_subagent_session_registry,
            )

            session = live_subagent_session_registry.get(
                get_session_ownership_key(self._ui.conversation_session_name),
                viewing_agent_id,
            )
            if session is not None:
                viewing_name = session.agent_name
        if not (active_persona or viewing_name):
            return None
        name = viewing_name if viewing_name is not None else active_persona
        suffix = " (viewing · ← back)" if viewing_name else ""
        return [
            ("", "| 🎭 "),
            ("bold", "Sub-agent:"),
            ("", f" {name}{suffix} "),
        ]

    def get_agent_activity_text(self) -> "AnyFormattedText":
        """One line per running sub-agent: #ordinal name · task — activity.

        This panel is the legend for the [name #ordinal] prefixes in the output
        stream. Empty when nothing is delegating, so it collapses to zero height.
        Refreshed by the app's periodic redraw (LLM_UI_REFRESH_INTERVAL).

        While a sub-agent's live view is showing, the panel stops listing the
        other sub-agents and advertises the way back to the parent session
        instead (Left Arrow).
        """
        viewing_agent_id = getattr(self._ui, "viewing_agent_id", None)
        if viewing_agent_id is not None:
            return [(CFG.LLM_UI_STYLE_FAINT, "Press ← to return to the parent")]
        agents = agent_activity_registry.active(
            session_id=get_session_ownership_key(self._ui.conversation_session_name)
        )
        # The Down-Arrow picker lists every live (running or just-finished)
        # sub-agent session, so the panel advertises it whenever one is
        # tracked — not only while something is currently running.
        # lazy: transitively heavy via internal — live_session.py imports
        # run_agent (zrb.llm.engine.agent.run.runner), which pulls in pydantic_ai.
        from zrb.llm.orchestration.subagent.live_session import (
            live_subagent_session_registry,
        )

        live = live_subagent_session_registry.active(
            session_id=get_session_ownership_key(self._ui.conversation_session_name)
        )
        if not agents and not live:
            return []
        lines: list = []
        for agent in agents:
            label = f" 🔧 #{agent.ordinal} {agent.name}"
            if agent.task:
                label += f" · {_truncate(agent.task, 50)}"
            if agent.last_line:
                label += f" — {_truncate(agent.last_line, 40)}"
            lines.append((CFG.LLM_UI_STYLE_THINKING, label))
        if agents:
            lines.append((CFG.LLM_UI_STYLE_FAINT, " ↓ talk to a sub-agent"))
        frags: list = []
        for style, text in lines:
            frags.append((style, text))
            frags.append(("", "\n"))
        return frags[:-1]  # drop trailing newline so height == line count

    def get_queued_messages_text(self) -> "AnyFormattedText":
        """The messages waiting for the running turn to finish, oldest first.

        Shown above the input while the queue is not empty, so what is still to
        come is visible without scrolling the transcript back, and which one Up
        Arrow has recalled for editing is marked. Empty when nothing is waiting,
        so the panel collapses to zero height.

        Only the first line of an already-echoed message is repeated here; the
        transcript holds the whole of it.
        """
        queue = getattr(self._ui, "effective_message_queue", None)
        entries = queue.pending() if queue is not None else ()
        if not entries:
            return []
        recalled = getattr(self._ui, "queued_edit_entry", None)
        rows: list[tuple[str, str]] = [
            ("", f" 📥 {len(entries)} queued · ↑ edit · Ctrl+X drop · Ctrl+G send now")
        ]
        for index, entry in enumerate(entries[:_MAX_QUEUED_LINES], start=1):
            is_recalled = entry is recalled
            rows.append(
                (
                    CFG.LLM_UI_STYLE_STATUS if is_recalled else CFG.LLM_UI_STYLE_FAINT,
                    f"{'▸' if is_recalled else ' '}{index}. "
                    f"{_truncate(entry.text, _QUEUED_LINE_CHARS)}",
                )
            )
        hidden = len(entries) - _MAX_QUEUED_LINES
        if hidden > 0:
            rows.append((CFG.LLM_UI_STYLE_FAINT, f"   … and {hidden} more"))
        frags: list = []
        for style, text in rows:
            frags.append((style, text))
            frags.append(("", "\n"))
        return frags[:-1]  # drop trailing newline so height == line count

    def get_status_bar_text(self) -> "AnyFormattedText":
        paint_timing.note_screen_painted()
        if self._ui.confirmation.current is not None:
            dots = getattr(self, "_confirmation_dots", 0)
            next_dots = (dots + 1) % 4
            setattr(self, "_confirmation_dots", next_dots)
            dot_str = "." * next_dots + " " * (3 - next_dots)
            assistant_name = self._ui.assistant_name
            return [
                (
                    CFG.LLM_UI_STYLE_CONFIRMATION,
                    f" 👋 {assistant_name} is waiting for confirmation{dot_str} ",
                ),
                *self._get_sandbox_fragment(),
            ]
        if self.is_thinking:
            dots = getattr(self, "_thinking_dots", 0)
            next_dots = (dots + 1) % 4
            setattr(self, "_thinking_dots", next_dots)
            dot_str = "." * next_dots + " " * (3 - next_dots)
            queued = cast(int, getattr(self._ui, "queued_message_count", 0))
            working_duration = self._get_working_duration()
            duration_suffix = f" ({working_duration})" if working_duration else ""
            return [
                (
                    CFG.LLM_UI_STYLE_THINKING,
                    f" ⏳ {self._ui.assistant_name} is working"
                    f"{duration_suffix}{dot_str} ",
                ),
                *self._get_tool_duration_fragment(),
                *(
                    [(CFG.LLM_UI_STYLE_STATUS, f" 📥 {queued} queued ")]
                    if queued
                    else []
                ),
                *self._get_token_usage_fragments(),
                *self._get_sandbox_fragment(),
            ]
        # Persistent Shift+Tab mode indicator (mirrors Claude Code's mode badge
        # near the prompt). `current_cycle_mode` lives on BaseUIModelCommands;
        # guard for lightweight UIs/mocks that don't compose it.
        get_mode = getattr(self._ui, "current_cycle_mode", None)
        mode = cast(str, get_mode()) if callable(get_mode) else "normal"
        result: list = [
            (CFG.LLM_UI_STYLE_STATUS, " 🚀 Ready "),
            (
                _get_mode_status_style(mode),
                f" {_MODE_STATUS_LABELS.get(mode, mode)} ",
            ),
            (f"fg:{CFG.LLM_UI_STYLE_FAINT}", "shift+tab to cycle "),
        ]
        result.extend(self._get_token_usage_fragments())
        result.extend(self._get_sandbox_fragment())
        return result

    def _get_sandbox_fragment(self) -> list[tuple[str, str]]:
        """The tool sandbox's state, asked of the switch rather than remembered.

        A badge written only when `/sandbox` runs would be missing in a session
        that started with the sandbox already on, and a status line that lies
        about containment is worse than no status line. Reading `CFG` at draw
        time cannot disagree with what the gate enforces.
        """
        if not is_sandbox_enabled_for(self._ui):
            return []
        return [(f"fg:{CFG.LLM_UI_STYLE_FAINT}", " 🐚 sandboxed ")]

    def _get_working_duration(self) -> str:
        """Current working-period duration, or empty when unavailable."""
        if not CFG.LLM_UI_SHOW_RUNTIME_TIMERS_ENABLED:
            return ""
        started_at = getattr(self._ui, "working_started_at", None)
        if started_at is None:
            return ""
        return format_elapsed(time.monotonic() - started_at)

    def _get_tool_duration_fragment(self) -> list:
        """Running-tool elapsed fragment; empty when no tool runs or off."""
        if not CFG.LLM_UI_SHOW_RUNTIME_TIMERS_ENABLED:
            return []
        running = getattr(self._ui, "running_tool", None)
        if running is None:
            return []
        elapsed = time.monotonic() - running.started_at
        return [
            (
                f"fg:{CFG.LLM_UI_STYLE_FAINT}",
                f" 🧰 {running.tool_name} {format_elapsed(elapsed)} ",
            )
        ]

    def get_badge_bar_text(self) -> "AnyFormattedText":
        """The status badges — each a feature's one-line state — on a line of
        their own above the status bar, so they stay put while the status bar
        changes; empty while no feature has one, and the row stays blank
        rather than closing up, because a row that opens and closes moves the
        transcript by a line each time."""
        badges = self._ui.status_badges
        if not badges:
            return []
        return [(CFG.LLM_UI_STYLE_STATUS, f" {'  ·  '.join(badges)} ")]

    def _get_token_usage_fragments(self) -> list[tuple[str, str]]:
        """Session token totals as status-bar fragments; empty until first run."""
        usage_part = getattr(self._ui, "usage", None)
        input_tokens, output_tokens = cast(
            tuple[int, int], getattr(usage_part, "session_token_usage", (0, 0))
        )
        if not input_tokens and not output_tokens:
            return []
        text = f" 💸 {_fmt_tokens(input_tokens)} in · {_fmt_tokens(output_tokens)} out"
        cached = cast(int, getattr(usage_part, "session_cache_read_tokens", 0))
        if cached:
            text += f" · {_fmt_tokens(cached)} cached"
        context = cast(int, getattr(usage_part, "context_tokens", 0))
        if context:
            text += f" · 🧠 {_fmt_tokens(context)} ctx"
        return [
            (CFG.LLM_UI_STYLE_FAINT, "\n"),
            (f"fg:{CFG.LLM_UI_STYLE_FAINT}", text + " "),
        ]


def _narrowed_width(width: int | None, indent: int) -> int | None:
    """*width* less *indent*, or None when the width itself is unknown.

    A line rendered at *width* and then indented would be *indent* columns too
    wide for the field, so the renderer gets the narrower number up front. Never
    below 1: rich still wraps at a tiny width, and this keeps that a bad look
    rather than a crash.
    """
    if width is None or not indent:
        return width
    return max(1, width - indent)


def _indent_lines(text: str, prefix: str) -> str:
    """Prefix every non-blank line of *text* with *prefix*.

    Blank lines stay empty: a paragraph break with trailing spaces is invisible
    in a terminal but travels into a copy-paste and into a diff.
    """
    if not prefix:
        return text
    return "\n".join(
        f"{prefix}{line}" if line.strip() else line for line in text.split("\n")
    )
