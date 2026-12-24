"""Arrow-key multiple-choice widget for the default `UI`.

Renders an `AskUserQuestion` `ChoiceSpec` as an in-layout selectable list
(no nested `Application` — that would fight the running full-screen app for
the terminal). The widget is a focusable `Window` in a framed panel that stands
in the input frame's place while a choice is up; its own key bindings drive
selection and resolve the active confirmation future via
`UIConfirmation.resolve_current`.

Selection model:
  - single-select: ↑/↓ move the cursor, Enter confirms the highlighted option.
  - multi-select: ↑/↓ move, Space toggles, Enter confirms all checked options.
  - a synthetic "✎ Type my own answer…" row drops to free-text: the widget
    closes, focus returns to the input field, and the next Enter resolves the
    same future with the typed text (via `handle_confirmation`).

Panel layering: the question's `context` (the facts needed to answer) renders
above the question, muted, and an option marked `recommended` carries a ★ in
its gutter. The panel takes at most a third of the screen (`app/docking.py`),
so a twenty-option question scrolls under the cursor instead of starving the
transcript, and a long context is ellipsized rather than pushing the options
out of view.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from zrb.llm.contracts.util.choice_spec_format import get_option_label
from zrb.llm.presentation.ui.default.app.docking import (
    RowWindow,
    framed_panel_height,
    panel_row_cap,
    rendered_row_count,
)
from zrb.llm.presentation.ui.default.app.focus import focus_widget, invalidate_app
from zrb.llm.presentation.ui.default.app.notice import append_notice
from zrb.llm.presentation.ui.default.selection_panel import (
    HINT_ROWS,
    count_choice_rows,
    render_choice_panel,
)

if TYPE_CHECKING:
    from prompt_toolkit.formatted_text import StyleAndTextTuples
    from prompt_toolkit.layout import Window
    from prompt_toolkit.layout.containers import AnyContainer

    from zrb.llm.presentation.ui.default.confirmation import UIConfirmation
    from zrb.llm.presentation.ui.default.ui import UI


class UISelection:
    """In-layout selection widget; pairs with `UIConfirmation`.

    Holds the `UIConfirmation` sibling directly so `handle_confirmation`'s
    fallback cannot loop back through `UI.handle_confirmation`, which
    dispatches here first.
    """

    def __init__(self, ui: "UI", confirmation: "UIConfirmation") -> None:
        self._ui = ui
        self._confirmation = confirmation

    def init_selection_state(self) -> None:
        """Initialize choice state and build the (hidden) widget."""
        self._active_choice: dict | None = None
        self._choice_cursor: int = 0
        self._choice_selected: set[int] = set()
        # Pending free-text capture: the checked labels to prepend to the typed
        # answer (None = none pending), plus the question and its context for
        # the echo.
        self._choice_freetext_prefix: str | None = None
        self._choice_freetext_question: str = ""
        self._choice_freetext_context: str = ""
        self._row_window = RowWindow()
        self._choice_window = self._create_choice_window()

    def has_active_choice(self) -> bool:
        """Whether a choice widget is currently being shown.

        Viewing a sub-agent supersedes the choice: its live view owns the
        panes, and its Enter routes to the agent's confirmation first.
        """
        return (
            getattr(self._ui, "viewing_agent_id", None) is None
            and self._active_choice is not None
        )

    @property
    def choice_cursor(self) -> int:
        """Index of the highlighted row in the active choice widget."""
        return self._choice_cursor

    @property
    def choice_selected(self) -> "set[int]":
        """Indices checked so far in a multi-select choice widget."""
        return self._choice_selected

    @property
    def choice_window(self) -> "Window | None":
        """The choice widget's window (None before `init_selection_state`)."""
        return getattr(self, "_choice_window", None)

    def begin_choice(self, spec: dict) -> None:
        self._active_choice = spec
        self._choice_cursor = 0
        self._choice_selected = set()
        self._row_window.reset()
        # A panel with no rows to paint is a bare frame, and in this slot it has
        # taken the input's rows to get there: on a terminal too short to give it
        # any, the question goes to the transcript instead.
        if panel_row_cap(self._ui) <= 0:
            self._start_unpaintable_choice(spec)
            return
        focus_widget(self._choice_window, "Choice-window")

    def fall_back_when_unpaintable(self) -> None:
        """Move a choice the terminal shrank out from under into the transcript.

        A choice that was opened where it had rows stays active when the screen
        shrinks: the layout hides the panel, but an active choice is still what
        makes the input read-only and what makes Enter confirm the highlighted
        row, so the answer would become option zero without the user seeing it.
        Closing it the way a choice that never fitted is closed keeps the
        question answerable in the one place that still paints. Called from
        every render, so the ordinary case costs two comparisons.
        """
        if self._active_choice is None:
            return
        if panel_row_cap(self._ui) > 0:
            return
        self._start_unpaintable_choice(self._active_choice)

    def end_choice(self) -> None:
        self._set_freetext_capture(None)
        if self._active_choice is None:
            return
        self._active_choice = None
        self._choice_cursor = 0
        self._choice_selected = set()
        focus_widget(self._ui.input_field, "Input-field")

    def choice_panel(self) -> "AnyContainer":
        """The framed panel, standing in the input frame's place while it runs.

        A choice makes the input dead — printable keys reach it only outside a
        choice (`filter=not_choice_active`, `app/keybinding.py`) — so the panel
        takes the input's rows instead of covering the transcript with a float
        (`create_layout`).
        """
        # lazy: heavy third-party
        from prompt_toolkit.widgets import Frame

        return Frame(
            self._choice_window,
            title="Select an answer",
            style="class:choice-frame",
            height=framed_panel_height(self.panel_rows),
        )

    def panel_rows(self) -> int:
        """Rows the panel paints: what the question has to show, capped.

        The rows come out of the transcript, so a twenty-option question must
        not take them all; what does not fit scrolls under the cursor.
        """
        spec = self._active_choice
        if spec is None:
            return 0
        frags, _ = self._render_panel(spec)
        return self._cap_panel_rows(frags)

    def move_choice_cursor(self, delta: int) -> None:
        """Move the selection cursor by `delta`, clamped."""
        if self._active_choice is None:
            return
        count = count_choice_rows(self._active_choice)
        self._choice_cursor = max(0, min(count - 1, self._choice_cursor + delta))
        self._invalidate()

    def toggle_choice_current(self) -> None:
        """Toggle the highlighted option in multi-select."""
        spec = self._active_choice
        if spec is None or not spec.get("multi_select"):
            return
        if self._choice_cursor == self._free_text_row(spec):
            return
        if self._choice_cursor in self._choice_selected:
            self._choice_selected.discard(self._choice_cursor)
        else:
            self._choice_selected.add(self._choice_cursor)
        self._invalidate()

    def confirm_choice(self) -> None:
        """Confirm the current selection, resolving the future."""
        spec = self._active_choice
        if spec is None:
            return
        if self._choice_cursor == self._free_text_row(spec):
            self._start_free_text_answer(spec)
        else:
            self._resolve_choice(spec)

    def handle_confirmation(self, event) -> bool:
        """Resolve a pending free-text capture, combining any checked options.

        When free-text was reached from a multi-select choice, the typed text is
        appended after the previously-checked option labels. Falls through to the
        plain text-confirmation handler when no choice free-text is pending.
        """
        prefix = self._choice_freetext_prefix
        if prefix is None:
            return self._confirmation.handle_confirmation(event)
        buff = event.current_buffer
        typed = buff.text.strip()
        question = self._choice_freetext_question
        context = self._choice_freetext_context
        self._set_freetext_capture(None)
        combined = ", ".join(part for part in (prefix, typed) if part)
        # Clear the typed answer before resolving so the restored draft (stashed
        # when the confirmation activated) is not wiped afterwards.
        buff.reset()
        echo = self._answer_echo(question, combined, context)
        self._ui.resolve_current(combined, echo=echo)
        return True

    def get_choice_text(self) -> "StyleAndTextTuples":
        """The rows the panel paints: at most the cap, scrolled to the cursor."""
        spec = self._active_choice
        if spec is None:
            return []
        frags, cursor_row = self._render_panel(spec)
        return self._row_window.slice(
            frags, cursor_row, self._cap_panel_rows(frags), footer=HINT_ROWS
        )

    def _set_freetext_capture(
        self, prefix: str | None, question: str = "", context: str = ""
    ) -> None:
        self._choice_freetext_prefix = prefix
        self._choice_freetext_question = question
        self._choice_freetext_context = context

    def _free_text_row(self, spec: dict) -> int:
        return count_choice_rows(spec) - 1

    def _start_unpaintable_choice(self, spec: dict) -> None:
        """Ask in the transcript, and take the answer as typed free text.

        The choice must close, not merely go unpainted: an active choice is what
        makes the input field read-only and what makes Enter confirm the
        highlighted option, so leaving it set would answer with option zero
        instead of what was typed. What stays is the pending free-text capture
        the synthetic row uses, so the next Enter resolves this as typed text.
        """
        self._echo_unpaintable_choice(spec)
        self.end_choice()
        self._set_freetext_capture(
            "", spec.get("question", ""), spec.get("context", "")
        )
        self._invalidate()

    def _echo_unpaintable_choice(self, spec: dict) -> None:
        """Put the question and its options in the transcript, for want of a panel."""
        lines = [f"\n❓ {spec.get('question', '')}\n"]
        lines += [f"  {line}\n" for line in spec.get("context", "").splitlines()]
        options = spec.get("options", [])
        lines += [
            f"  {get_option_label(option, index)}\n"
            for index, option in enumerate(options)
        ]
        lines.append("  ✎ Type your answer and press Enter.\n")
        self._append_now("".join(lines))

    def _create_choice_window(self) -> "Window":
        # lazy: heavy third-party
        from prompt_toolkit.key_binding import KeyBindings
        from prompt_toolkit.layout import Window
        from prompt_toolkit.layout.controls import FormattedTextControl

        kb = KeyBindings()

        @kb.add("up")
        def _(event):
            self.move_choice_cursor(-1)

        @kb.add("down")
        def _(event):
            self.move_choice_cursor(1)

        @kb.add("space")
        def _(event):
            self.toggle_choice_current()

        @kb.add("enter")
        def _(event):
            self.confirm_choice()

        control = FormattedTextControl(
            self.get_choice_text, focusable=True, key_bindings=kb
        )
        # Backstop for `get_choice_text`'s own wrapping: a mis-measured line
        # (wide glyph, resize mid-paint) wraps instead of clipping.
        return Window(
            content=control,
            style="class:choice",
            dont_extend_height=True,
            wrap_lines=True,
        )

    def _start_free_text_answer(self, spec: dict) -> None:
        """Close the widget and leave the future pending for the input's next Enter.

        The checked options become the answer's prefix.
        """
        checked = sorted(self._choice_selected) if spec.get("multi_select") else []
        prefix = self._join_labels(spec, checked)
        self.end_choice()
        self._set_freetext_capture(
            prefix, spec.get("question", ""), spec.get("context", "")
        )
        self._append_now("\n  ✎ Type your answer and press Enter:\n")
        self._invalidate()

    def _resolve_choice(self, spec: dict) -> None:
        indices = [self._choice_cursor]
        if spec.get("multi_select"):
            indices = sorted(self._choice_selected) or indices
        answer = self._join_labels(spec, indices)
        echo = self._answer_echo(
            spec.get("question", ""), answer, spec.get("context", "")
        )
        self._ui.resolve_current(answer, echo=echo)

    def _join_labels(self, spec: dict, indices: "list[int]") -> str:
        options = spec.get("options", [])
        return ", ".join(
            get_option_label(options[i], i) for i in indices if 0 <= i < len(options)
        )

    def _answer_echo(self, question: str, answer: str, context: str = "") -> str:
        """Scrollback record left after the widget closes: question + answer.

        The whole context is recorded here — the panel truncates it to fit on
        screen, so scrollback is where its long form lives.
        """
        quoted = "".join(f"  {line}\n" for line in context.splitlines())
        return f"\n❓ {question}\n{quoted}  ✔ {answer}\n"

    def _render_panel(self, spec: dict) -> "tuple[StyleAndTextTuples, int]":
        return render_choice_panel(
            spec,
            width=self._wrap_width(),
            cursor=self._choice_cursor,
            selected=self._choice_selected,
            row_cap=panel_row_cap(self._ui),
        )

    def _cap_panel_rows(self, frags: "StyleAndTextTuples") -> int:
        return min(rendered_row_count(frags), panel_row_cap(self._ui))

    def _wrap_width(self) -> int:
        """Usable text width inside the panel.

        Four columns go to the full-width `Frame`'s border and padding; falls
        back to a default when the width is unknown.
        """
        columns = getattr(self._ui, "output_field_width", None)
        return max(24, (columns or 84) - 4)

    def _append_now(self, text: str) -> None:
        """Append to output now, bypassing the confirmation buffer guard.

        `append_to_output` buffers output while a confirmation is pending, and
        the free-text future still is, so the slot is cleared for the write.
        """
        append_notice(self._ui, text, kind="text")

    def _invalidate(self) -> None:
        invalidate_app("Choice-widget")
