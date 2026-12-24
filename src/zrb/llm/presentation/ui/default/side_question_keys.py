"""Key bindings for the `/btw` side-question panel (`UISideQuestion`).

The panel holds the focus while it is shown, so these bindings are what a
reader's keys reach: scrolling the answer, closing the panel, and forwarding
typing and editing to the input field the panel docks above.
"""

from __future__ import annotations

import string
import unicodedata
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from prompt_toolkit.key_binding import KeyBindings

    from zrb.llm.presentation.ui.default.side_question import UISideQuestion
    from zrb.llm.presentation.ui.default.ui import UI


def is_message_text(data: str) -> bool:
    """Whether *data* is text the user typed rather than a key's own encoding.

    Reject terminal controls (including escape sequences), not all characters
    `str.isprintable()` rejects: a typed non-breaking space or emoji joiner
    belongs in the input field too.
    """
    return bool(data) and all(unicodedata.category(char) != "Cc" for char in data)


def create_side_question_keybindings(
    panel: "UISideQuestion", ui: "UI", page_rows: int
) -> "KeyBindings":
    """Bind the keys a focused panel receives.

    Up/Down (with PageUp/PageDown/Home/End) move the panel's cursor, which
    scrolls the answer: `up` here must not reach the input field's own `up`,
    which recalls a queued message. Enter and Esc close the panel without
    submitting the draft. Other exact application bindings still win over the
    application-level catch-all that forwards typed characters.
    """
    # lazy: heavy third-party
    from prompt_toolkit.key_binding import KeyBindings

    kb = KeyBindings()
    _add_dismiss_bindings(kb, panel)
    _add_input_editing_bindings(kb, ui)
    _add_scroll_bindings(kb, page_rows)
    _add_typing_bindings(kb, panel)
    return kb


def _add_dismiss_bindings(kb: "KeyBindings", panel: "UISideQuestion") -> None:
    @kb.add("enter")
    @kb.add("escape")
    def _(event):
        panel.dismiss()


def _add_input_editing_bindings(kb: "KeyBindings", ui: "UI") -> None:
    """Route the keys that edit a draft to the input's buffer.

    The catch-all reads a key's own encoding: Backspace, Delete and Left/Right
    arrive as control sequences, which `is_message_text` refuses, so a draft
    started under the panel could not be corrected without these.
    """

    @kb.add("backspace")
    def _(event):
        ui.input_field.buffer.delete_before_cursor()

    @kb.add("delete")
    def _(event):
        ui.input_field.buffer.delete()

    @kb.add("left")
    def _(event):
        ui.input_field.buffer.cursor_left()

    @kb.add("right")
    def _(event):
        ui.input_field.buffer.cursor_right()


def _add_scroll_bindings(kb: "KeyBindings", page_rows: int) -> None:
    @kb.add("up")
    def _(event):
        event.current_buffer.cursor_up()

    @kb.add("down")
    def _(event):
        event.current_buffer.cursor_down()

    @kb.add("pageup")
    def _(event):
        event.current_buffer.cursor_up(count=page_rows)

    @kb.add("pagedown")
    def _(event):
        event.current_buffer.cursor_down(count=page_rows)

    @kb.add("home")
    def _(event):
        event.current_buffer.cursor_position = 0

    @kb.add("end")
    def _(event):
        event.current_buffer.cursor_position = len(event.current_buffer.text)


def _add_typing_bindings(kb: "KeyBindings", panel: "UISideQuestion") -> None:
    """Bind every printable character on the panel to typing in the input.

    A character reaches the input through the application-level catch-all, but
    prompt_toolkit reserves four of them — `/` and `?` start a search in a
    read-only buffer, `n`/`N` jump to the next match in it — and an exact key
    outranks that catch-all: those four moved the panel's cursor instead of
    typing. Bound on the panel's own control, they take the same path as every
    other character. The catch-all still carries characters outside ASCII,
    which cannot be enumerated here.
    """

    def type_to_input(event) -> None:
        panel.handle_typed_text(event.data)

    for char in string.printable:
        if char in "\t\n\r\x0b\x0c":
            continue
        kb.add(char)(type_to_input)
