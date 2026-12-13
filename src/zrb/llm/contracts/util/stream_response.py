"""Rendering an agent's stream of events into a transcript.

`StreamEventHandler` follows a run — text, thinking, tool calls, usage, todos — and
`StreamedBlock` is one stretch of it, which is what lets a block settle into a fold the
same way it streamed. The indentation constants put a resumed session's replayed answers
where a live turn had put them.
"""

import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Literal, NamedTuple

from zrb.llm.contracts.util.spoken import SpokenSplitter
from zrb.llm.contracts.util.spoken_reply import OUTPUT_TOOL_NAME, SpokenReply
from zrb.llm.contracts.util.tool_args import (
    is_empty_tool_args,
    parse_tool_args_value,
    truncate_tool_args_values,
)

if TYPE_CHECKING:
    from zrb.llm.engine.agent.types import (
        AgentRunResultEvent,
        AgentStreamEvent,
        PartDeltaEvent,
        PartStartEvent,
        ToolCallEvent,
        ToolResultEvent,
    )

PrintKind = Literal[
    "text", "streaming", "progress", "tool_call", "usage", "thinking", "todo_progress"
]

# Minimum seconds between "Prepare tool parameters" spinner repaints: thousands
# of tool-arg deltas would otherwise flood stdout and add write latency.
_PROGRESS_REPAINT_INTERVAL = 0.1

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


class _BlockContent(NamedTuple):
    """What a block accumulated: the screen text it printed, plus the
    undecorated source of that text."""

    full: str
    source: str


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
        self._print_fn = print_fn
        self._usage_callback = usage_callback
        self._indentation = EVENT_INDENT * indent_level
        self._continuation = f"{self._indentation}{CONTINUATION_PAD}"
        self._show_tool_call_detail = show_tool_call_detail
        self._show_tool_result = show_tool_result
        self._tool_block_recorder = tool_block_recorder
        self._on_text_settle = on_text_settle
        self._on_tool_prepare_update = on_tool_prepare_update
        self._on_tool_call_start = on_tool_call_start
        self._on_tool_call_end = on_tool_call_end

        self._progress_chars = ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"]
        self._progress_idx = 0
        self._last_progress_time = 0.0
        self._was_tool_call_delta = False
        self._was_tool_call_start = False
        # A handler is rebuilt on every tool-approval round-trip, so it starts
        # mid-turn and its first line needs the separator too.
        self._event_prefix = f"\n{self._indentation}"
        self._printed_tool_ids = set()
        self._thinking = StreamedBlock(
            "thinking",
            "🧠 Thought",
            on_thinking_start,
            on_thinking_collapse,
            self._format_content,
            print_fn,
        )
        self._text = StreamedBlock(
            "streaming",
            TEXT_BLOCK_LABEL,
            on_text_start,
            on_text_collapse,
            self._format_content,
            print_fn,
        )
        # What the model wrote, with the `<spoken>` markers taken out: the
        # screen shows the whole reply, but never a marker, which belongs to
        # the speech feature alone.
        self._spoken = SpokenSplitter()
        # Part `.index` -> `tool_call_id` (deltas carry only `.index`), and
        # each call's prefix when its placeholder opened.
        self._tool_prepare_index_map: dict[int, str] = {}
        self._tool_prepare_prefix: dict[str, str] = {}
        # The indexes of the output tool's own parts. Its arguments are the
        # answer, not a tool call, so the screen neither announces nor shows
        # them; the answer itself is rendered when the run ends.
        self._output_tool_indexes: set[int] = set()

    @property
    def indentation(self) -> str:
        return self._indentation

    @property
    def show_tool_call_detail(self) -> bool:
        return self._show_tool_call_detail

    @property
    def show_tool_result(self) -> bool:
        return self._show_tool_result

    @property
    def progress_idx(self) -> int:
        return self._progress_idx

    @progress_idx.setter
    def progress_idx(self, value: int) -> None:
        self._progress_idx = value

    @property
    def was_tool_call_delta(self) -> bool:
        return self._was_tool_call_delta

    @was_tool_call_delta.setter
    def was_tool_call_delta(self, value: bool) -> None:
        self._was_tool_call_delta = value

    @property
    def was_tool_call_start(self) -> bool:
        return self._was_tool_call_start

    @property
    def event_prefix(self) -> str:
        return self._event_prefix

    @property
    def continuation(self) -> str:
        """The column this handler's wrapped lines are streamed at.

        A UI that renders a settled block asks for it (`set_stream_indentation`)
        so the prose lands where it was already being read.
        """
        return self._continuation

    @property
    def printed_tool_ids(self) -> set:
        return self._printed_tool_ids

    def _format_content(
        self, content: str, preserve_leading_newline: bool = False
    ) -> str:
        has_trailing_newline = content.endswith("\n")
        if has_trailing_newline:
            content = content[:-1]

        if preserve_leading_newline:
            if content.startswith("\n"):
                result = "\n" + content[1:].replace("\n", f"\n{self._continuation}")
            else:
                result = "\n" + content.replace("\n", f"\n{self._continuation}")
        else:
            result = content.replace("\n", f"\n{self._continuation}")

        if has_trailing_newline:
            result += "\n"

        return result

    def fprint(
        self,
        content: str,
        preserve_leading_newline: bool = False,
        kind: PrintKind = "text",
    ):
        result = self._format_content(content, preserve_leading_newline)
        return self._print_fn(result, kind)

    def _print_toggle_line(
        self,
        collapsed: str,
        full: str,
        preserve_leading_newline: bool = False,
        kind: PrintKind = "tool_call",
    ):
        """Print a line that may later be expanded, when a recorder is wired;
        otherwise print `collapsed`."""
        if self._tool_block_recorder is not None and collapsed != full:
            formatted_collapsed = self._format_content(
                collapsed, preserve_leading_newline
            )
            formatted_full = self._format_content(full, preserve_leading_newline)
            self._tool_block_recorder(formatted_collapsed, formatted_full)
            return
        self.fprint(
            collapsed, preserve_leading_newline=preserve_leading_newline, kind=kind
        )

    async def __call__(self, event: "AgentStreamEvent"):
        # lazy: zrb internal (heavy via transitive)
        from zrb.llm.engine.agent.types import (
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
            self._was_tool_call_delta = False

        if not skip_prefix_update:
            self._event_prefix = f"\n{self._indentation}"

    def _update_tool_prepare(self, tool_call_id: str, text: str) -> None:
        """Print/replace `tool_call_id`'s own "Prepare tool parameters" line.

        Keyed per tool call so interleaved argument streams of parallel calls
        never overwrite each other's line.
        """
        if self._on_tool_prepare_update is None:
            return
        prefix = self._tool_prepare_prefix.get(tool_call_id, self._event_prefix)
        formatted = self._format_content(
            f"{prefix}{text}" if text else "", preserve_leading_newline=bool(text)
        )
        self._on_tool_prepare_update(tool_call_id, formatted)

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

    def _shown(self, content: str) -> str:
        """*content* as the screen shows it: without the `<spoken>` markers,
        which belong to the ear alone."""
        return self._spoken.feed(content)[0]

    def handle_part_start(self, event: "PartStartEvent") -> bool:
        # lazy: zrb internal (heavy via transitive)
        from zrb.llm.engine.agent.types import TextPart, ToolCallPart

        # A model response opens with its thinking, its prose, or a tool call at
        # index zero — one index zero per response, so a part start there after
        # another response is the boundary of the one the run did not keep,
        # because the output shape rejected the prose and the same turn asked
        # again. It folds into its own line rather than settling into the
        # transcript, so a rejected draft is not drawn as a second answer.
        #
        # A tool call whose own arguments were the last thing streamed is the
        # exception: pydantic-ai emits a part start at an index it already
        # started when a call's arguments finish before its name arrives, and
        # that index can be zero inside one response. Folding there would hide
        # prose the model wrote while the call was being assembled, which is
        # what `_settle_text` below is for.
        if self._is_response_opening(event):
            self._text.close()

        # A part boundary closes the previous part, except thinking-after-
        # thinking: some providers stream one thought as several ThinkingParts,
        # which should collapse into one block.
        if isinstance(event.part, (ToolCallPart, TextPart)):
            self._thinking.close()
        # Likewise a non-text part ends an open text response; a new
        # TextPart merges into it.
        if not isinstance(event.part, TextPart):
            self._settle_text()

        if isinstance(event.part, ToolCallPart):
            # The output tool's arguments are the reply: a value in a field,
            # not a call the user made. Nothing is announced or shown for it;
            # `AgentRunResultEvent` renders the answer when the run ends.
            if event.part.tool_name == OUTPUT_TOOL_NAME:
                self._output_tool_indexes.add(event.index)
                return True
            # Static placeholder; streaming providers overwrite it with the
            # spinner on the first ToolCallPartDelta, others leave it as-is.
            if not self._show_tool_call_detail:
                if self._on_tool_prepare_update is not None:
                    tool_call_id = event.part.tool_call_id
                    self._tool_prepare_index_map[event.index] = tool_call_id
                    self._tool_prepare_prefix[tool_call_id] = self._event_prefix
                    self._update_tool_prepare(
                        tool_call_id, "🔄 Prepare tool parameters..."
                    )
                else:
                    # A `\r`-animated line; correct only for non-overlapping calls.
                    self.fprint(
                        f"{self._event_prefix}🔄 Prepare tool parameters...",
                        preserve_leading_newline=True,
                        kind="progress",
                    )
                self._was_tool_call_start = True
            return True

        if isinstance(event.part, TextPart):
            content = get_event_part_content(event)
            # Marked on the first chunk so the icon survives into `full`.
            if not self._text.is_open:
                self._text.open(self._event_prefix)
                # A new block is a new message: an unclosed block in the last
                # one runs to its end, not into this one.
                self._spoken.reset()
                marker = "💬 "
            else:
                marker = ""
            content = self._shown(content)
            if content or marker:
                self._text.stream(
                    f"{self._event_prefix}{marker}{content}",
                    preserve_leading_newline=True,
                    source=content,
                )
        else:
            content = get_event_part_content(event)
            # Only the first part of a thinking streak gets the 🧠 lead-in.
            if not self._thinking.is_open:
                self._thinking.open(self._event_prefix)
                marker = "🧠 "
            else:
                marker = ""
            self._thinking.stream(
                f"{self._event_prefix}{marker}{content}", preserve_leading_newline=True
            )
        self._was_tool_call_delta = False
        self._was_tool_call_start = False
        return False

    def _is_response_opening(self, event: "PartStartEvent") -> bool:
        """Whether a part start begins a model response rather than naming a
        call that is already streaming.

        A response has one part index zero, so a start there is a new response —
        except for a tool call whose own arguments were the last thing streamed:
        pydantic-ai emits a start at an index it already started when a call's
        arguments finish before its name arrives, which is the same response.
        """
        # lazy: zrb internal (heavy via transitive)
        from zrb.llm.engine.agent.types import ToolCallPart

        if event.index != 0:
            return False
        if isinstance(event.part, ToolCallPart):
            return not self._was_tool_call_delta
        return True

    def handle_part_delta(self, event: "PartDeltaEvent"):
        # lazy: zrb internal (heavy via transitive)
        from zrb.llm.engine.agent.types import (
            TextPartDelta,
            ThinkingPartDelta,
            ToolCallPartDelta,
        )

        if isinstance(event.delta, TextPartDelta):
            self._text.stream(
                self._shown(event.delta.content_delta or ""),
                preserve_leading_newline=False,
            )
            self._was_tool_call_delta = False
            self._was_tool_call_start = False
        elif isinstance(event.delta, ThinkingPartDelta):
            # None when a provider delivers thinking via provider_details.
            self._thinking.stream(
                event.delta.content_delta or "", preserve_leading_newline=False
            )
            self._was_tool_call_delta = False
            self._was_tool_call_start = False
        elif isinstance(event.delta, ToolCallPartDelta):
            if event.index in self._output_tool_indexes:
                return
            if self._show_tool_call_detail:
                self.fprint(f"{event.delta.args_delta}", kind="tool_call")
                self._was_tool_call_delta = True
                self._was_tool_call_start = False
            else:
                tool_call_id = self._tool_prepare_index_map.get(event.index)
                if (
                    tool_call_id is not None
                    and self._on_tool_prepare_update is not None
                ):
                    now = time.monotonic()
                    if now - self._last_progress_time < _PROGRESS_REPAINT_INTERVAL:
                        return
                    self._last_progress_time = now
                    progress_char = self._progress_chars[self._progress_idx]
                    self._progress_idx = (self._progress_idx + 1) % len(
                        self._progress_chars
                    )
                    self._update_tool_prepare(
                        tool_call_id, f"🔄 Prepare tool parameters {progress_char}"
                    )
                    return
                if not self._was_tool_call_delta and not self._was_tool_call_start:
                    self.fprint("\n", kind="progress")
                # Set before the throttle so handle_tool_call's `\r` cleanup
                # still fires after a throttled delta.
                self._was_tool_call_delta = True
                self._was_tool_call_start = False
                now = time.monotonic()
                if now - self._last_progress_time < _PROGRESS_REPAINT_INTERVAL:
                    return
                self._last_progress_time = now
                progress_char = self._progress_chars[self._progress_idx]
                self._print_fn(
                    f"\r{self._indentation}🔄 Prepare tool parameters {progress_char}",
                    "progress",
                )
                self._progress_idx = (self._progress_idx + 1) % len(
                    self._progress_chars
                )

    def handle_tool_call(self, event: "ToolCallEvent"):
        tool_name = event.part.tool_name
        if tool_name == OUTPUT_TOOL_NAME:
            return
        tool_call_id = event.part.tool_call_id
        if self._on_tool_call_start is not None:
            self._on_tool_call_start(event.part.tool_name, tool_call_id)
        if self._on_tool_prepare_update is not None:
            self._update_tool_prepare(tool_call_id, "")
            self._tool_prepare_prefix.pop(tool_call_id, None)
        elif self._was_tool_call_delta and not self._show_tool_call_detail:
            self._print_fn("\r", "progress")

        if tool_call_id not in self._printed_tool_ids:
            self._printed_tool_ids.add(tool_call_id)
            # AskUserQuestion's args are rendered by the selection widget.
            # No trailing "\n": whatever prints next supplies its own.
            if tool_name == "AskUserQuestion":
                line = f"{self._event_prefix}🧰 {tool_call_id} | {tool_name}"
                self.fprint(line, preserve_leading_newline=True, kind="tool_call")
            else:
                args = get_event_part_args(event)
                full_args = get_event_part_args(event, full=True)
                collapsed = (
                    f"{self._event_prefix}🧰 {tool_call_id} | {tool_name} {args}"
                )
                full = (
                    f"{self._event_prefix}🧰 {tool_call_id} | {tool_name} {full_args}"
                )
                self._print_toggle_line(collapsed, full, preserve_leading_newline=True)
        self._was_tool_call_delta = False

    def handle_tool_result(self, event: "ToolResultEvent"):
        if event.part.tool_name == OUTPUT_TOOL_NAME:
            return
        if self._on_tool_call_end is not None:
            self._on_tool_call_end(event.tool_call_id)
        if self._show_tool_result:
            self.fprint(
                f"{self._event_prefix}🔠 {event.tool_call_id} | Return {event.part.content}",
                preserve_leading_newline=True,
                kind="tool_call",
            )
        else:
            collapsed = f"{self._event_prefix}🔠 {event.tool_call_id} Executed"
            full = (
                f"{self._event_prefix}🔠 {event.tool_call_id} | "
                f"Return {event.part.content}"
            )
            self._print_toggle_line(collapsed, full, preserve_leading_newline=True)
        self._was_tool_call_delta = False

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
        if not body:
            return
        if not self._text.is_open:
            self._text.open(self._event_prefix)
            self._spoken.reset()
            marker = "💬 "
        else:
            marker = ""
        # A structured reply's body carries no marker, so it is shown as it was
        # written: through the splitter, a `<spoken>` the body quotes in prose
        # would lose the tag here while the transcript kept it.
        shown = body
        self._text.stream(
            f"{self._event_prefix}{marker}{shown}",
            preserve_leading_newline=True,
            source=shown,
        )

    def handle_run_result(self, event: "AgentRunResultEvent"):
        # Clear any tool that never got a result event.
        if self._on_tool_call_end is not None:
            self._on_tool_call_end(None)
        self._render_structured_body(event)
        self._flush_text()
        self._thinking.close()
        self._text.close()
        usage = event.result.usage
        if self._usage_callback is not None:
            self._usage_callback(usage, _last_request_usage(event.result))
        usage_msg = " ".join(
            [
                "💸",
                f"(Requests: {usage.requests} |",
                f"Tool Calls: {usage.tool_calls} |",
                f"Total: {usage.total_tokens})",
                f"Input: {usage.input_tokens} |",
                f"Audio Input: {usage.input_audio_tokens} |",
                f"Output: {usage.output_tokens} |",
                f"Audio Output: {usage.output_audio_tokens} |",
                f"Cache Read: {usage.cache_read_tokens} |",
                f"Cache Write: {usage.cache_write_tokens} |",
                f"Details: {usage.details}",
            ]
        )
        self.fprint(
            f"{self._event_prefix}{usage_msg}",
            preserve_leading_newline=True,
            kind="usage",
        )
        self._was_tool_call_delta = False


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


def _last_request_usage(result: Any) -> Any:
    """The last `ModelResponse`'s per-request usage = current context size.

    `RunUsage` sums the whole run, so it cannot report window occupancy.
    """
    for message in reversed(result.all_messages()):
        usage = getattr(message, "usage", None)
        if usage is not None:
            return usage
    return None


def get_event_part_args(
    event: "AgentStreamEvent | ToolCallEvent", full: bool = False
) -> Any:
    """The event part's tool-call args, values truncated unless `full`."""
    if not hasattr(event, "part"):
        return {}
    part = getattr(event, "part")
    if not hasattr(part, "args"):
        return {}
    args = getattr(part, "args")
    if is_empty_tool_args(args):
        return {}
    parsed = parse_tool_args_value(args)
    if parsed is not None:
        return truncate_tool_args_values(parsed, full=full)
    return args


def get_event_part_content(event: "AgentStreamEvent") -> str:
    if not hasattr(event, "part"):
        return ""
    part = getattr(event, "part")
    if hasattr(part, "content"):
        return getattr(part, "content")
    return ""
