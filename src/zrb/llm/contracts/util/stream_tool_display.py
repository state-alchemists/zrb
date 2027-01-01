"""How a run's tool calls show on screen: prepare spinner, call line, result line."""

import time
from collections.abc import Callable
from typing import TYPE_CHECKING

from zrb.llm.contracts.util.spoken_reply import OUTPUT_TOOL_NAME
from zrb.llm.contracts.util.stream_event_fields import get_event_part_args
from zrb.llm.contracts.util.stream_line_printer import LinePrinter
from zrb.llm.contracts.util.streamed_block import PrintKind

if TYPE_CHECKING:
    from zrb.llm.contracts.types import (
        ToolCallEvent,
        ToolCallPart,
        ToolCallPartDelta,
        ToolResultEvent,
    )

# Thousands of tool-arg deltas would otherwise flood stdout and add write latency.
_PROGRESS_REPAINT_INTERVAL = 0.1
_PROGRESS_CHARS = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")
_PREPARE_TEXT = "🔄 Prepare tool parameters"
_ASK_USER_TOOL_NAME = "AskUserQuestion"


class ProgressSpinner:
    """Spinner frames, handed out at most once per repaint interval."""

    def __init__(self) -> None:
        self.index = 0
        self._last_time = 0.0

    def next_char(self) -> str | None:
        now = time.monotonic()
        if now - self._last_time < _PROGRESS_REPAINT_INTERVAL:
            return None
        self._last_time = now
        char = _PROGRESS_CHARS[self.index]
        self.index = (self.index + 1) % len(_PROGRESS_CHARS)
        return char


class ToolCallDisplay:
    """Renders tool-call parts, calls and results for one `StreamEventHandler`."""

    def __init__(
        self,
        printer: LinePrinter,
        show_call_detail: bool = False,
        show_result: bool = False,
        block_recorder: Callable[[str, str], None] | None = None,
        on_prepare_update: Callable[[str, str], None] | None = None,
        on_call_start: Callable[[str, str], None] | None = None,
        on_call_end: Callable[[str | None], None] | None = None,
    ):
        self._printer = printer
        self._show_call_detail = show_call_detail
        self._show_result = show_result
        self._block_recorder = block_recorder
        self._on_prepare_update = on_prepare_update
        self._on_call_start = on_call_start
        self._on_call_end = on_call_end
        self.spinner = ProgressSpinner()
        self.was_delta = False
        self.was_start = False
        self.printed_ids: set[str] = set()
        # Deltas carry only a part `.index`; each call's prefix is kept from
        # when its placeholder opened.
        self._prepare_index_map: dict[int, str] = {}
        self._prepare_prefix: dict[str, str] = {}
        # The output tool's arguments are the answer, not a tool call: the
        # screen neither announces nor shows them, the run's end renders them.
        self._output_tool_indexes: set[int] = set()

    def reset_flags(self) -> None:
        self.was_delta = False
        self.was_start = False

    def start_part(self, index: int, part: "ToolCallPart") -> None:
        if part.tool_name == OUTPUT_TOOL_NAME:
            self._output_tool_indexes.add(index)
            return
        if self._show_call_detail:
            return
        if self._on_prepare_update is not None:
            self._prepare_index_map[index] = part.tool_call_id
            self._prepare_prefix[part.tool_call_id] = self._printer.prefix
            self._update_prepare(part.tool_call_id, f"{_PREPARE_TEXT}...")
        else:
            self._printer.write(
                f"{self._printer.prefix}{_PREPARE_TEXT}...",
                preserve_leading_newline=True,
                kind="progress",
            )
        self.was_start = True

    def stream_delta(self, index: int, delta: "ToolCallPartDelta") -> None:
        if index in self._output_tool_indexes:
            return
        if self._show_call_detail:
            self._printer.write(f"{delta.args_delta}", kind="tool_call")
            self.was_delta = True
            self.was_start = False
        elif self._on_prepare_update is not None and index in self._prepare_index_map:
            self._repaint_prepare_line(self._prepare_index_map[index])
        else:
            self._repaint_shared_line()

    def show_call(self, event: "ToolCallEvent") -> None:
        tool_name = event.part.tool_name
        if tool_name == OUTPUT_TOOL_NAME:
            return
        tool_call_id = event.part.tool_call_id
        if self._on_call_start is not None:
            self._on_call_start(tool_name, tool_call_id)
        self._erase_prepare_line(tool_call_id)
        if tool_call_id not in self.printed_ids:
            self.printed_ids.add(tool_call_id)
            self._print_call_line(event, tool_name, tool_call_id)
        self.was_delta = False

    def show_result(self, event: "ToolResultEvent") -> None:
        if event.part.tool_name == OUTPUT_TOOL_NAME:
            return
        if self._on_call_end is not None:
            self._on_call_end(event.tool_call_id)
        prefix = self._printer.prefix
        full = f"{prefix}🔠 {event.tool_call_id} | Return {event.part.content}"
        if self._show_result:
            self._printer.write(full, preserve_leading_newline=True, kind="tool_call")
        else:
            collapsed = f"{prefix}🔠 {event.tool_call_id} Executed"
            self._print_toggle_line(collapsed, full)
        self.was_delta = False

    def clear_running_call(self) -> None:
        """Clear any tool that never got a result event."""
        if self._on_call_end is not None:
            self._on_call_end(None)

    def _repaint_prepare_line(self, tool_call_id: str) -> None:
        spinner_char = self.spinner.next_char()
        if spinner_char is not None:
            self._update_prepare(tool_call_id, f"{_PREPARE_TEXT} {spinner_char}")

    def _repaint_shared_line(self) -> None:
        if not self.was_delta and not self.was_start:
            self._printer.write("\n", kind="progress")
        # Set before the throttle so show_call's `\r` cleanup still fires
        # after a throttled delta.
        self.was_delta = True
        self.was_start = False
        spinner_char = self.spinner.next_char()
        if spinner_char is not None:
            indentation = self._printer.indentation
            self._printer.emit(
                f"\r{indentation}{_PREPARE_TEXT} {spinner_char}", "progress"
            )

    def _erase_prepare_line(self, tool_call_id: str) -> None:
        if self._on_prepare_update is not None:
            self._update_prepare(tool_call_id, "")
            self._prepare_prefix.pop(tool_call_id, None)
        elif self.was_delta and not self._show_call_detail:
            self._printer.emit("\r", "progress")

    def _print_call_line(
        self, event: "ToolCallEvent", tool_name: str, tool_call_id: str
    ) -> None:
        head = f"{self._printer.prefix}🧰 {tool_call_id} | {tool_name}"
        if tool_name == _ASK_USER_TOOL_NAME:
            # The selection widget renders its arguments.
            self._printer.write(head, preserve_leading_newline=True, kind="tool_call")
            return
        collapsed = f"{head} {get_event_part_args(event)}"
        full = f"{head} {get_event_part_args(event, full=True)}"
        self._print_toggle_line(collapsed, full)

    def _print_toggle_line(
        self, collapsed: str, full: str, kind: PrintKind = "tool_call"
    ) -> None:
        """Record a line that can expand later, when a recorder is wired;
        otherwise print `collapsed`."""
        if self._block_recorder is not None and collapsed != full:
            self._block_recorder(
                self._printer.format(collapsed, True), self._printer.format(full, True)
            )
            return
        self._printer.write(collapsed, preserve_leading_newline=True, kind=kind)

    def _update_prepare(self, tool_call_id: str, text: str) -> None:
        """Print or replace one call's own "Prepare tool parameters" line.

        Keyed per tool call so interleaved argument streams of parallel calls
        never overwrite each other's line.
        """
        if self._on_prepare_update is None:
            return
        prefix = self._prepare_prefix.get(tool_call_id, self._printer.prefix)
        formatted = self._printer.format(
            f"{prefix}{text}" if text else "", preserve_leading_newline=bool(text)
        )
        self._on_prepare_update(tool_call_id, formatted)
