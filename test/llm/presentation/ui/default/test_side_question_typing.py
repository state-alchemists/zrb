"""A character typed at the `/btw` panel lands in the input.

The panel is a read-only answer view that holds the focus, so text typed at it
starts a message. prompt_toolkit binds four of those characters for searching a
read-only buffer, and an exact key outranks the application-level catch-all that
forwards typing — so those four moved the panel's cursor instead. The dispatch
is what the bug was, so this drives a real application rather than the binding
table: a binding-table test passes on the broken tree.
"""

import asyncio
from typing import Any
from unittest.mock import MagicMock, patch

from zrb.llm.presentation.ui.default.side_question import UISideQuestion

LONG_ANSWER = "\n".join(f"line {i}" for i in range(40))


class _FakeUI:
    """The bits of the default `UI` the panel reads."""

    # Replaced with the live application's own field in the test below.
    input_field: Any
    insert_input_text: Any

    def __init__(self) -> None:
        self.input_field = MagicMock(name="input_field")
        self.output_field_width = 80
        self.is_waiting_for_answer = False
        self.insert_input_text = MagicMock(name="insert_input_text")

    def render_markdown(self, text: str, width: int | None = None) -> str:
        return f"<md width={width}>{text}</md>"


def test_a_character_a_read_only_buffer_reserves_types_instead_of_searching():
    """`/` and `?` start a search in a read-only buffer and `n`/`N` jump to its
    next match; typed at the panel, all four belong in the input."""
    asyncio.run(_type_reserved_keys_live())


async def _type_reserved_keys_live() -> None:
    # lazy: heavy third-party — the test drives a real prompt_toolkit application
    from prompt_toolkit.application import Application, create_app_session
    from prompt_toolkit.application.current import set_app
    from prompt_toolkit.input import create_pipe_input
    from prompt_toolkit.key_binding import KeyBindings, KeyPress
    from prompt_toolkit.keys import Keys
    from prompt_toolkit.layout import HSplit, Layout
    from prompt_toolkit.output import DummyOutput
    from prompt_toolkit.widgets import TextArea

    # lazy: heavy third-party — the real focus call the panel uses
    from zrb.llm.presentation.ui.default.app.focus import focus_widget

    input_field = TextArea(multiline=True)
    ui = _FakeUI()
    ui.input_field = input_field
    ui.insert_input_text = input_field.buffer.insert_text
    panel = UISideQuestion(ui)
    panel.init_side_question_state()
    window = panel.side_question_window
    assert window is not None

    # The product's application-level catch-all while the panel is focused.
    app_keybindings = KeyBindings()

    @app_keybindings.add(Keys.Any)
    def _(event):
        panel.handle_typed_text(event.data)

    layout = Layout(HSplit([input_field, window]), focused_element=input_field)
    with create_pipe_input() as pipe_input:
        with create_app_session(input=pipe_input, output=DummyOutput()):
            app = Application(layout=layout, key_bindings=app_keybindings)
            with (
                set_app(app),
                patch(
                    "zrb.llm.presentation.ui.default.side_question.focus_widget",
                    focus_widget,
                ),
            ):
                panel.begin("why?")
                panel.end(LONG_ANSWER)
                assert app.layout.current_buffer is window.buffer
                cursor = window.buffer.cursor_position

                for key in ("n", "N", "/", "?"):
                    app.key_processor.feed(KeyPress(key, key))
                    app.key_processor.process_keys()

                assert input_field.buffer.text == "nN/?"
                assert window.buffer.cursor_position == cursor
                assert app.layout.current_buffer is window.buffer
