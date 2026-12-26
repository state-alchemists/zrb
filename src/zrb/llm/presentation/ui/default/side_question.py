"""`/btw` side-question panel for the default `UI`.

A side question is answered off to the side and never saved to history, so its
answer must not scroll the transcript the user is reading. `UISideQuestion`
shows it in the same framed panel the choice widget uses, docked above the
input: the question, then the answer once it arrives, at a fixed height that
scrolls instead of swallowing the screen.

It docks above the input: typing here starts a message in the input, so hiding
the input would make that typing blind. The panel takes the focus while it is
shown, so Up/Down walk the answer instead of recalling a queued message; a
prompt already waiting keeps the focus where it is, since that field is what
the turn is blocked on.

* `begin(question)` — open the panel and say the answer is coming. Returns a
  token naming that question.
* `end(answer, request)` / `fail(message, request)` — fill it in, but only when
  `request` is still the panel's current question.
* `dismiss()` — close it.

One panel serves every `/btw`, and answers arrive in their own background
tasks, so an older question's answer can finish after a newer one opened the
panel. The token is how a late answer recognizes that the panel has moved on
and stays out of it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from zrb.llm.presentation.ui.default.app.docking import (
    framed_panel_height,
    panel_content_height,
    panel_row_cap,
)
from zrb.llm.presentation.ui.default.app.focus import focus_widget, invalidate_app
from zrb.llm.presentation.ui.default.app.notice import append_notice
from zrb.llm.presentation.ui.default.side_question_keys import (
    create_side_question_keybindings,
    is_message_text,
)

if TYPE_CHECKING:
    from prompt_toolkit.layout.containers import AnyContainer
    from prompt_toolkit.widgets import TextArea

    from zrb.llm.presentation.ui.default.ui import UI

PANEL_HEIGHT = 12
"""Rows the panel shows before its own text scrolls."""

PANEL_PAGE_ROWS = PANEL_HEIGHT - 2
"""Rows PageUp/PageDown move, leaving two lines of the previous text in view."""


_PENDING = "  … thinking\n"


class UISideQuestion:
    """The `/btw` panel: one question, one answer, until dismissed."""

    def __init__(self, ui: "UI") -> None:
        self._ui = ui
        self._window: "TextArea | None" = None
        self._reset_state()

    def init_side_question_state(self) -> None:
        """Initialize the panel state and build its (hidden) widget."""
        self._reset_state()
        self._window = self._create_window()

    @property
    def side_question_window(self) -> "TextArea | None":
        """The panel's window, or None before `init_side_question_state`."""
        return self._window

    @property
    def is_active(self) -> bool:
        """Whether the panel is currently shown."""
        return self._is_active

    def has_rows(self) -> bool:
        """Whether the docked panel is up and has a row to paint.

        A docked panel whose content height is zero still spends the `Frame`'s
        border rows, so the layout shows an empty box and the transcript pays
        for it. The container is gated on this instead of `is_active`.
        """
        return self._is_active and self.panel_rows() > 0

    def begin(self, question: str) -> object:
        """Open the panel for *question*, replacing any previous answer.

        Returns the token that `end`, `fail` and `cancel` must present: a
        token from an earlier question no longer matches, so its answer is
        dropped instead of being shown under this question.
        """
        self._question = question.strip()
        self._request = request = object()
        self._last_answer = None
        self._shown_body = None
        if panel_row_cap(self._ui) <= 0:
            # No rows to dock into: the question goes to the transcript, and
            # `end` puts the answer there with it.
            self._is_active = False
            append_notice(self._ui, f"\n💭 {self._question}\n")
            self._invalidate()
            return request
        self._is_active = True
        self._fill(self._echo(_PENDING))
        self._focus_panel("Side-question")
        self._invalidate()
        return request

    def is_current(self, request: object | None) -> bool:
        """Whether *request* is the question the panel is showing now."""
        return request is None or request is self._request

    def end(self, answer: str, request: object | None = None) -> None:
        """Show the finished answer, rendered at the pane's width.

        An answer whose panel was replaced or dismissed is dropped; the token
        belongs only to the question that opened it.
        """
        if not self.is_current(request):
            return
        self._last_answer = answer
        if not self._is_active:
            self._ui.display.append_answer(answer)
            return
        self._render_and_fill(answer)

    def show(self, title: str, body: str) -> None:
        """Show *title* and *body* until dismissed — a command's reply panel.

        The body is laid out by its writer (`/usage` draws a fixed-width
        table), so it is shown as written: no markdown pass, and nothing for
        `rewrap` to redo. The panel is shared with `/btw`, and whatever asked
        for it last owns it — a side answer still on its way is dropped rather
        than painted over this, because its token no longer matches.
        """
        self._question = title.strip()
        self._request = None
        self._last_answer = None
        self._shown_body = body
        if panel_row_cap(self._ui) <= 0:
            # Same transcript fallback as `BaseUI.show_panel`.
            self._is_active = False
            append_notice(self._ui, f"\n{self._question}\n{body}\n")
            self._shown_body = None
            self._invalidate()
            return
        self._is_active = True
        self._fill(f"  {self._question}\n{body}")
        self._focus_panel("Panel")
        self._invalidate()

    def rewrap(self) -> None:
        """Re-render the shown answer at the current width.

        Called from the app's after-render hook, so it runs on every frame — a
        no-op unless an answer is showing and the width changed. The reader's
        position is kept as the end of the buffer or a (line, column) pair, not
        a raw offset, which would land on different content once lines re-wrap.
        """
        if not self._is_active or self._last_answer is None:
            return
        if self._ui.output_field_width == self._rendered_width:
            return
        self._render_and_fill(self._last_answer, self._cursor_for_rewrap())

    def fail(self, message: str, request: object | None = None) -> None:
        """Show why the side question could not be answered."""
        if not self.is_current(request):
            return
        self._last_answer = None
        if not self._is_active:
            append_notice(self._ui, f"  ❌ {message}\n")
            return
        self._fill(self._echo(f"  ❌ {message}\n"))

    def fall_back_when_unpaintable(self) -> None:
        """Move a side answer the terminal shrank away from into the transcript.

        The panel leaves the layout once it has no rows, but it is still what
        `end` writes into: the answer would land in a buffer nobody paints, and
        the question would never be read either. Closing it here is the same
        move `begin` makes on a screen that never had the rows — after this,
        `end` appends the answer to the transcript, because that is where an
        inactive panel's answer goes.
        """
        if not self._is_active:
            return
        if panel_row_cap(self._ui) > 0:
            return
        self._is_active = False
        # The token stays: a pending answer still belongs to this question.
        append_notice(self._ui, f"\n💭 {self._question}\n")
        if self._shown_body is not None:
            append_notice(self._ui, f"{self._shown_body}\n")
            self._shown_body = None
        if self._last_answer is not None:
            self._ui.display.append_answer(self._last_answer)
            self._last_answer = None
        self._fill("")
        focus_widget(self._ui.input_field, "Input-field")
        self._invalidate()

    def cancel(self, request: object | None = None) -> None:
        """Close the panel if *request* is the question it is showing.

        Cancelling an older background task must not close a panel a newer
        `/btw` opened.
        """
        if not self.is_current(request):
            return
        self.dismiss()

    def dismiss(self) -> None:
        """Close the panel and return focus to the input box."""
        if not self._is_active:
            # Drop the token even for a question that went to the transcript, so
            # a late background answer does not print under a closed question.
            self._request = None
            return
        self._is_active = False
        self._request = None
        self._last_answer = None
        self._shown_body = None
        self._fill("")
        focus_widget(self._ui.input_field, "Input-field")
        self._invalidate()

    def handle_typed_text(self, data: str) -> None:
        """Type *data* into the input while the panel has the focus.

        The panel is a read-only answer view: a character typed into it starts a
        message instead. A selected passage is being read or copied, not typed
        over, and a key's own encoding (an escape sequence, a control character)
        is not message text.
        """
        window = self._window
        if window is not None and window.buffer.selection_state:
            return
        if not is_message_text(data):
            return
        self._ui.insert_input_text(data)

    def side_question_panel(self) -> "AnyContainer":
        """The framed panel, docked above the input while a side answer is up
        (see `create_layout` for where a panel goes)."""
        # lazy: heavy third-party
        from prompt_toolkit.widgets import Frame

        if self._window is None:
            raise RuntimeError(
                "init_side_question_state was not called before side_question_panel"
            )
        return Frame(
            self._window,
            title="Side question · esc closes",
            style="class:side-question-frame",
            height=framed_panel_height(self.panel_rows),
        )

    def panel_rows(self) -> int:
        """Rows the panel paints: its own fixed height, capped for the screen.

        `PANEL_HEIGHT` is the panel's own scheme — a body of that many rows that
        scrolls itself, with `PANEL_PAGE_ROWS` for PageUp/PageDown. A short
        terminal lowers it to the cap instead of pushing the transcript off the
        bottom; it never grows past `PANEL_HEIGHT` for a longer answer.
        """
        return min(PANEL_HEIGHT, panel_row_cap(self._ui))

    def _reset_state(self) -> None:
        self._question = ""
        self._is_active = False
        # Identifies the question the panel currently shows; None once closed.
        self._request: object | None = None
        # The raw markdown of the answer shown, for `rewrap`; None while the
        # panel shows a pending or failure message, or nothing.
        self._last_answer: str | None = None
        # A command reply's body (`show`), which `fall_back_when_unpaintable`
        # hands to the transcript when the screen shrinks under the panel.
        self._shown_body: str | None = None
        self._rendered_width: int | None = None

    def _focus_panel(self, name: str) -> None:
        """Take the focus so Up/Down scroll the answer instead of recalling a message.

        A prompt waiting for the user keeps it: that field is what the turn is
        blocked on, and `/btw` is routed ahead of a pending approval.
        """
        if not self._ui.is_waiting_for_answer:
            focus_widget(self._window, name)

    def _cursor_for_rewrap(self) -> "int | tuple[int, int] | None":
        """The reader's position, anchored for `_fill` to re-find in the new text.

        `None` (the new end) when they were at the old text's end, otherwise a
        (line, column) pair that keeps them near the content they were reading.
        """
        window = self._window
        if window is None:
            return 0
        text, cursor = window.buffer.text, window.buffer.cursor_position
        if cursor >= len(text):
            return None
        return _get_line_and_column(text, cursor)

    def _echo(self, body: str) -> str:
        return f"💭 {self._question}\n\n{body}"

    def _render(self, answer: str) -> str:
        """Render markdown to what the panel's lexer expects: styled lines."""
        return self._ui.render_markdown(answer, self._ui.output_field_width)

    def _render_and_fill(
        self, answer: str, cursor_position: "int | tuple[int, int] | None" = 0
    ) -> None:
        """Render `answer` at the current width and fill the panel with it.

        Records the width it rendered at, so `rewrap` can tell a stale render
        from a current one.
        """
        self._rendered_width = self._ui.output_field_width
        self._fill(self._echo(self._render(answer)), cursor_position)

    def _fill(
        self, text: str, cursor_position: "int | tuple[int, int] | None" = 0
    ) -> None:
        """Replace the panel's text, placing the cursor at `cursor_position`.

        An int is an offset (the first line by default), `None` is the text's
        end, and a `(line, column)` pair is resolved against the new text.
        """
        window = self._window
        if window is None:
            return
        # lazy: heavy third-party
        from prompt_toolkit.document import Document

        if cursor_position is None:
            position = len(text)
        elif isinstance(cursor_position, tuple):
            position = _get_text_offset(text, *cursor_position)
        else:
            position = min(cursor_position, len(text))
        window.buffer.set_document(
            Document(text, cursor_position=position), bypass_readonly=True
        )
        self._invalidate()

    def _create_window(self) -> "TextArea":
        # lazy: heavy third-party
        from prompt_toolkit.widgets import TextArea

        # lazy: heavy third-party — the ANSI lexer the output pane also uses
        from zrb.llm.presentation.ui.default.app.lexer import (
            CLIStyleLexer,
            apply_style_escape_mapping,
        )

        panel = TextArea(
            text="",
            read_only=True,
            wrap_lines=True,
            scrollbar=False,
            height=panel_content_height(self.panel_rows),
            focusable=True,
            lexer=CLIStyleLexer(),
            style="class:side-question",
        )
        apply_style_escape_mapping(panel)
        # TextArea takes no `key_bindings` argument; attach them to its control.
        panel.control.key_bindings = create_side_question_keybindings(
            self, self._ui, PANEL_PAGE_ROWS
        )
        return panel

    def _invalidate(self) -> None:
        invalidate_app("Side-question")


def _get_line_and_column(text: str, offset: int) -> tuple[int, int]:
    """The 0-indexed (line, column) `offset` falls on within `text`."""
    before = text[:offset]
    line = before.count("\n")
    column = len(before) - (before.rfind("\n") + 1)
    return line, column


def _get_text_offset(text: str, line: int, column: int) -> int:
    """The character offset of `(line, column)` within `text`, clamped to it.

    An out-of-range line or column lands on `text`'s nearest edge instead of
    raising — the caller resolved the pair against a different (older) text,
    so a shorter new one is expected, not a bug to surface here.
    """
    lines = text.split("\n")
    line = max(0, min(line, len(lines) - 1))
    column = max(0, min(column, len(lines[line])))
    return sum(len(earlier) + 1 for earlier in lines[:line]) + column
