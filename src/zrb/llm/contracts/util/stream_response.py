"""Rendering an agent's stream of events into a transcript.

`StreamEventHandler` follows a run — text, thinking, tool calls, usage, todos — and
`StreamedBlock` is one stretch of it, which is what lets a block settle into a fold the
same way it streamed. The indentation constants put a resumed session's replayed answers
where a live turn had put them.
"""

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from zrb.llm.contracts.util.spoken import SpokenSplitter
from zrb.llm.contracts.util.spoken_reply import SpokenReply
from zrb.llm.contracts.util.stream_event_fields import (
    format_usage_line,
    get_event_part_content,
    last_request_usage,
)
from zrb.llm.contracts.util.stream_line_printer import LinePrinter
from zrb.llm.contracts.util.stream_tool_display import ToolCallDisplay

if TYPE_CHECKING:
    from zrb.llm.contracts.types import (
        AgentRunResultEvent,
        AgentStreamEvent,
        PartDeltaEvent,
        PartStartEvent,
        ToolCallEvent,
        ToolResultEvent,
    )

from zrb.llm.contracts.util.streamed_block import (  # noqa: F401 -- re-exported
    CONTINUATION_PAD,
    DEFAULT_ICON_INDENTATION,
    DEFAULT_STREAM_INDENTATION,
    EVENT_INDENT,
    TEXT_BLOCK_LABEL,
    PrintKind,
    StreamedBlock,
    icon_indentation,
)

_TEXT_MARKER = "💬 "
_THINKING_MARKER = "🧠 "


class StreamEventHandler:
    """Stateful handler for agent stream events."""

    def __init__(
        self,
        print_fn: Callable[[str, str], Any],
        indent_level: int = 1,
        show_tool_call_detail: bool = False,
        show_tool_result: bool = False,
        usage_callback: Callable[..., None] | None = None,
        tool_block_recorder: Callable[[str, str], None] | None = None,
        on_thinking_start: Callable[[], None] | None = None,
        on_thinking_collapse: Callable[[str, str], None] | None = None,
        on_text_start: Callable[[], None] | None = None,
        on_text_collapse: Callable[[str, str], None] | None = None,
        on_text_settle: Callable[[str], None] | None = None,
        on_tool_prepare_update: Callable[[str, str], None] | None = None,
        on_tool_call_start: Callable[[str, str], None] | None = None,
        on_tool_call_end: Callable[[str | None], None] | None = None,
    ):
        self._printer = LinePrinter(print_fn, indent_level)
        self._usage_callback = usage_callback
        self._show_tool_call_detail = show_tool_call_detail
        self._show_tool_result = show_tool_result
        self._on_text_settle = on_text_settle
        self._tools = ToolCallDisplay(
            self._printer,
            show_call_detail=show_tool_call_detail,
            show_result=show_tool_result,
            block_recorder=tool_block_recorder,
            on_prepare_update=on_tool_prepare_update,
            on_call_start=on_tool_call_start,
            on_call_end=on_tool_call_end,
        )
        self._thinking = self._new_block(
            "thinking", "🧠 Thought", on_thinking_start, on_thinking_collapse
        )
        self._text = self._new_block(
            "streaming", TEXT_BLOCK_LABEL, on_text_start, on_text_collapse
        )
        # The screen shows the whole reply but never a `<spoken>` marker, which
        # belongs to the speech feature alone.
        self._spoken = SpokenSplitter()

    @property
    def indentation(self) -> str:
        return self._printer.indentation

    @property
    def show_tool_call_detail(self) -> bool:
        return self._show_tool_call_detail

    @property
    def show_tool_result(self) -> bool:
        return self._show_tool_result

    @property
    def progress_idx(self) -> int:
        return self._tools.spinner.index

    @progress_idx.setter
    def progress_idx(self, value: int) -> None:
        self._tools.spinner.index = value

    @property
    def was_tool_call_delta(self) -> bool:
        return self._tools.was_delta

    @was_tool_call_delta.setter
    def was_tool_call_delta(self, value: bool) -> None:
        self._tools.was_delta = value

    @property
    def was_tool_call_start(self) -> bool:
        return self._tools.was_start

    @property
    def event_prefix(self) -> str:
        return self._printer.prefix

    @property
    def continuation(self) -> str:
        """The column this handler's wrapped lines are streamed at.

        A UI that renders a settled block asks for it (`set_stream_indentation`)
        so the prose lands where it was already being read.
        """
        return self._printer.continuation

    @property
    def printed_tool_ids(self) -> set:
        return self._tools.printed_ids

    def fprint(
        self,
        content: str,
        preserve_leading_newline: bool = False,
        kind: PrintKind = "text",
    ):
        return self._printer.write(content, preserve_leading_newline, kind)

    async def __call__(self, event: "AgentStreamEvent"):
        # lazy: zrb internal (heavy via transitive)
        from zrb.llm.contracts.types import (
            AgentRunResultEvent,
            FinalResultEvent,
            PartDeltaEvent,
            PartStartEvent,
            ToolCallEvent,
            ToolResultEvent,
        )

        skip_prefix_update = False

        if isinstance(event, PartStartEvent):
            skip_prefix_update = self.handle_part_start(event)
        elif isinstance(event, PartDeltaEvent):
            self.handle_part_delta(event)
        elif isinstance(event, ToolCallEvent):
            self.handle_tool_call(event)
        elif isinstance(event, ToolResultEvent):
            self.handle_tool_result(event)
        elif isinstance(event, AgentRunResultEvent):
            self.handle_run_result(event)
        elif isinstance(event, FinalResultEvent):
            self._tools.was_delta = False

        if not skip_prefix_update:
            self._printer.reset_prefix()

    def handle_part_start(self, event: "PartStartEvent") -> bool:
        # lazy: zrb internal (heavy via transitive)
        from zrb.llm.contracts.types import TextPart, ToolCallPart

        if self._is_response_opening(event):
            self._text.close()
        if isinstance(event.part, (ToolCallPart, TextPart)):
            self._thinking.close()
        if not isinstance(event.part, TextPart):
            self._settle_text()

        if isinstance(event.part, ToolCallPart):
            self._tools.start_part(event.index, event.part)
            return True
        if isinstance(event.part, TextPart):
            self._start_text_part(event)
        else:
            self._start_thinking_part(event)
        self._tools.reset_flags()
        return False

    def handle_part_delta(self, event: "PartDeltaEvent"):
        # lazy: zrb internal (heavy via transitive)
        from zrb.llm.contracts.types import (
            TextPartDelta,
            ThinkingPartDelta,
            ToolCallPartDelta,
        )

        if isinstance(event.delta, TextPartDelta):
            self._text.stream(
                self._strip_spoken_markers(event.delta.content_delta or ""),
                preserve_leading_newline=False,
            )
            self._tools.reset_flags()
        elif isinstance(event.delta, ThinkingPartDelta):
            # None when a provider delivers thinking via provider_details.
            self._thinking.stream(
                event.delta.content_delta or "", preserve_leading_newline=False
            )
            self._tools.reset_flags()
        elif isinstance(event.delta, ToolCallPartDelta):
            self._tools.stream_delta(event.index, event.delta)

    def handle_tool_call(self, event: "ToolCallEvent"):
        self._tools.show_call(event)

    def handle_tool_result(self, event: "ToolResultEvent"):
        self._tools.show_result(event)

    def handle_run_result(self, event: "AgentRunResultEvent"):
        self._tools.clear_running_call()
        self._render_structured_body(event)
        self._flush_text()
        self._thinking.close()
        self._text.close()
        usage = event.result.usage
        if self._usage_callback is not None:
            self._usage_callback(usage, last_request_usage(event.result))
        self.fprint(
            f"{self._printer.prefix}{format_usage_line(usage)}",
            preserve_leading_newline=True,
            kind="usage",
        )
        self._tools.was_delta = False

    def _is_response_opening(self, event: "PartStartEvent") -> bool:
        """Whether a part start begins a model response rather than naming a
        call that is already streaming.

        A response has one part index zero, so a start there is a new response —
        except for a tool call whose own arguments were the last thing streamed:
        pydantic-ai emits a start at an index it already started when a call's
        arguments finish before its name arrives, which is the same response.
        """
        # lazy: zrb internal (heavy via transitive)
        from zrb.llm.contracts.types import ToolCallPart

        if event.index != 0:
            return False
        if isinstance(event.part, ToolCallPart):
            return not self._tools.was_delta
        return True

    def _settle_text(self) -> None:
        """End an open text block as an intermediate one.

        Text a following part closes is prose written before a tool call, not
        the turn's answer — `handle_run_result` closes that one — so the block
        is settled rather than collapsed: the UI renders it in full where the
        streamed copy was, and the run's answer is still rendered once at the
        end.
        """
        self._flush_text()
        source = self._text.settle()
        if source and self._on_text_settle is not None:
            # The column is not passed here: a UI learns it once, through
            # `set_stream_indentation`, so this hook keeps the one-argument
            # contract `llm-custom-ui.md` documents.
            self._on_text_settle(source)

    def _flush_text(self) -> None:
        """Print what the end of a piece held back, as the block closes.

        The splitter holds a trailing `<spo` in case the next piece completes
        `<spoken>`; there is no next piece here, so it was prose after all.
        """
        shown = self._spoken.flush()[0]
        if shown and self._text.is_open:
            self._text.stream(shown, preserve_leading_newline=False)

    def _start_text_part(self, event: "PartStartEvent") -> None:
        marker = self._open_text_block()
        content = self._strip_spoken_markers(get_event_part_content(event))
        if content or marker:
            self._stream_text_line(marker, content)

    def _start_thinking_part(self, event: "PartStartEvent") -> None:
        marker = ""
        if not self._thinking.is_open:
            self._thinking.open(self._printer.prefix)
            marker = _THINKING_MARKER
        self._thinking.stream(
            f"{self._printer.prefix}{marker}{get_event_part_content(event)}",
            preserve_leading_newline=True,
        )

    def _render_structured_body(self, event: "AgentRunResultEvent") -> None:
        """Show the structured reply's body in the streamed copy.

        The output tool's parts are hidden while they stream, so without this
        the run ends having shown no answer at all. The durable copy is still
        appended by the UI; this is the echo that folds into it.
        """
        result = getattr(event.result, "output", None)
        if not isinstance(result, SpokenReply):
            return
        body = result.body.strip()
        if body:
            # Shown as written, not through the splitter: a `<spoken>` the body
            # quotes in prose would lose the tag here while the transcript kept it.
            self._stream_text_line(self._open_text_block(), body)

    def _open_text_block(self) -> str:
        """Open the text block if it is closed; return the icon its first line needs."""
        if self._text.is_open:
            return ""
        self._text.open(self._printer.prefix)
        self._spoken.reset()
        return _TEXT_MARKER

    def _stream_text_line(self, marker: str, content: str) -> None:
        self._text.stream(
            f"{self._printer.prefix}{marker}{content}",
            preserve_leading_newline=True,
            source=content,
        )

    def _strip_spoken_markers(self, content: str) -> str:
        """*content* as the screen shows it: without the `<spoken>` markers,
        which belong to the ear alone."""
        return self._spoken.feed(content)[0]

    def _new_block(
        self,
        kind: PrintKind,
        label: str,
        on_start: Callable[[], None] | None,
        on_collapse: Callable[[str, str], None] | None,
    ) -> StreamedBlock:
        return StreamedBlock(
            kind, label, on_start, on_collapse, self._printer.format, self._printer.emit
        )


def create_event_handler(
    print_fn: Callable[[str, str], Any],
    indent_level: int = 1,
    show_tool_call_detail: bool = False,
    show_tool_result: bool = False,
    usage_callback: Callable[..., None] | None = None,
    tool_block_recorder: Callable[[str, str], None] | None = None,
    on_thinking_start: Callable[[], None] | None = None,
    on_thinking_collapse: Callable[[str, str], None] | None = None,
    on_text_start: Callable[[], None] | None = None,
    on_text_collapse: Callable[[str, str], None] | None = None,
    on_text_settle: Callable[[str], None] | None = None,
    on_tool_prepare_update: Callable[[str, str], None] | None = None,
    on_tool_call_start: Callable[[str, str], None] | None = None,
    on_tool_call_end: Callable[[str | None], None] | None = None,
):
    """Create an event handler for agent stream events.

    Args:
        print_fn: Function to print output. Called as print_fn(text, kind) where
                  kind is one of "text", "progress", "tool_call", "usage", "thinking".
        indent_level: Indentation level for nested output.
        show_tool_call_detail: Whether to show detailed tool call parameters.
        show_tool_result: Whether to show tool result content.
        usage_callback: Called with the run's `RunUsage` when the run completes.
        tool_block_recorder: Called with (collapsed, full) instead of printing
            a tool-call/result line, so the UI can make it expandable.
        on_thinking_start: Called before a thinking block's first chunk.
        on_thinking_collapse: Called with (collapsed, full) when a thinking
            block ends; `full` is every chunk sent to print_fn for it.
        on_text_start: Called before a text response's first chunk.
        on_text_collapse: Called with (collapsed, full) whenever a text block
            ends without being settled; that is the run's final text response,
            and also a draft a new model response replaced, so it can fire
            more than once in a run; same contract as `on_thinking_collapse`.
        on_text_settle: Called with a text block's own text (no indentation, no
            leading icon — indentation would make a markdown renderer read it as
            code) when a tool call or another part ends it before the run does.
            That prose is not the answer — `on_text_collapse`'s block is — so the
            UI can leave it on screen in full, rendered, instead of collapsing it
            into a hint. The column it was streamed at is not an argument here,
            so this hook keeps the one-argument contract `llm-custom-ui.md`
            documents: a UI that renders the block asks for it through its own
            `set_stream_indentation`, which `setup_print_and_events` calls.
        on_tool_prepare_update: Called with (tool_call_id, text) to print or
            replace that call's own "Prepare tool parameters" line (empty
            text erases it). Without it, a single `\\r`-animated line is used,
            correct only when tool calls don't overlap.
        on_tool_call_start: Called with (tool_name, tool_call_id) when a tool
            call is about to execute.
        on_tool_call_end: Called with the finished call's id, and with
            ``None`` (clear whatever is running) when the run ends.
    """
    return StreamEventHandler(
        print_fn=print_fn,
        indent_level=indent_level,
        show_tool_call_detail=show_tool_call_detail,
        show_tool_result=show_tool_result,
        usage_callback=usage_callback,
        tool_block_recorder=tool_block_recorder,
        on_thinking_start=on_thinking_start,
        on_thinking_collapse=on_thinking_collapse,
        on_text_start=on_text_start,
        on_text_collapse=on_text_collapse,
        on_text_settle=on_text_settle,
        on_tool_prepare_update=on_tool_prepare_update,
        on_tool_call_start=on_tool_call_start,
        on_tool_call_end=on_tool_call_end,
    )
