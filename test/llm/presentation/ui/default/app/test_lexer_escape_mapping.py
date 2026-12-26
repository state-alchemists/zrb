"""Painted columns map to buffer positions past the escapes the lexer hides."""

from unittest.mock import MagicMock, patch

from prompt_toolkit.data_structures import Point
from prompt_toolkit.document import Document
from prompt_toolkit.layout.processors import (
    HighlightSelectionProcessor,
    TransformationInput,
)
from prompt_toolkit.lexers import SimpleLexer
from prompt_toolkit.mouse_events import MouseButton, MouseEvent, MouseEventType
from prompt_toolkit.widgets import TextArea

from zrb.llm.presentation.ui.default.app.layout import create_output_field
from zrb.llm.presentation.ui.default.app.lexer import (
    CLIStyleLexer,
    StyleEscapeProcessor,
    apply_style_escape_mapping,
)
from zrb.util.cli.style import remove_selection_style


def _transform_line(text: str, lineno: int = 0):
    """Run `StyleEscapeProcessor` over one line, lexed the way the pane lexes it."""
    document = Document(text)
    fragments = CLIStyleLexer().lex_document(document)(lineno)
    return StyleEscapeProcessor().apply_transformation(
        TransformationInput(
            MagicMock(), document, lineno, lambda i: i, fragments, 80, 24, MagicMock()
        )
    )


class TestStyleEscapeProcessor:
    def test_a_painted_column_maps_to_the_character_painted_there(self):
        line = "see \x1b[1;37mpath.jsonl\x1b[0m end"
        transformation = _transform_line(line)
        painted = "see path.jsonl end"
        for column, char in enumerate(painted):
            assert line[transformation.display_to_source(column)] == char

    def test_a_buffer_position_maps_to_the_column_it_is_painted_in(self):
        line = "a\x1b[31mb\x1b[0mc"
        transformation = _transform_line(line)
        assert transformation.source_to_display(line.index("b")) == 1
        assert transformation.source_to_display(line.index("c")) == 2
        assert transformation.source_to_display(len(line)) == 3

    def test_the_column_past_the_last_character_is_the_end_of_the_line(self):
        line = "\x1b[1mbold\x1b[0m"
        transformation = _transform_line(line)
        assert transformation.display_to_source(4) == len(line)

    def test_the_fragments_pass_through_unchanged(self):
        line = "\x1b[31mRed\x1b[0m Normal"
        transformation = _transform_line(line)
        assert transformation.fragments == [("#ff0000", "Red"), ("", " Normal")]

    def test_a_line_without_escapes_keeps_the_identity_maps(self):
        transformation = _transform_line("plain text")
        assert transformation.display_to_source(5) == 5
        assert transformation.source_to_display(5) == 5

    def test_only_the_asked_line_is_mapped(self):
        transformation = _transform_line("\x1b[1mfirst\x1b[0m\nsecond", lineno=1)
        assert transformation.display_to_source(3) == 3


def test_style_escape_mapping_runs_before_the_selection_highlight():
    """The highlight reads positions through the maps before it: after the
    mapping, or it paints a region the copy does not take."""
    text_area = TextArea(lexer=CLIStyleLexer())
    apply_style_escape_mapping(text_area)
    control = text_area.control
    assert control.include_default_input_processors is False
    assert isinstance(control.input_processors[0], StyleEscapeProcessor)
    assert any(
        isinstance(processor, HighlightSelectionProcessor)
        for processor in control.input_processors[1:]
    )


def test_a_lexer_that_paints_the_escapes_gets_no_mapping():
    """Under any other lexer the escapes are painted, so a column already is
    a buffer position."""
    text_area = TextArea(lexer=SimpleLexer())
    processors_before = list(text_area.control.input_processors)
    apply_style_escape_mapping(text_area)
    control = text_area.control
    assert control.include_default_input_processors is True
    assert control.input_processors == processors_before


def test_a_drag_over_painted_escapes_copies_what_it_covers():
    output_field = create_output_field("", SimpleLexer())
    output_field.buffer.set_document(
        Document("\x1b[31mred\x1b[0m\n"), bypass_readonly=True
    )
    # Columns 0-5 paint `\x1b[31m`, then `red`: no escape is hidden.
    assert _drag(output_field, 0, 5, 8) == "red"


def _drag(output_field: TextArea, row: int, start: int, end: int) -> str:
    """Drag across `row` from column `start` to `end`; what Ctrl+C would copy."""
    control = output_field.control
    app = MagicMock()
    app.layout.current_control = control
    # The history load is a background task, and there is no running loop.
    output_field.buffer.load_history_if_not_yet_loaded = lambda: None
    with patch("prompt_toolkit.layout.controls.get_app", return_value=app):
        control.create_content(width=200, height=10)
        for event_type, column in (
            (MouseEventType.MOUSE_DOWN, start),
            (MouseEventType.MOUSE_MOVE, end),
        ):
            control.mouse_handler(
                MouseEvent(
                    Point(x=column, y=row), event_type, MouseButton.LEFT, frozenset()
                )
            )
    buffer = output_field.buffer
    selection = buffer.selection_state
    assert selection is not None
    begin = min(selection.original_cursor_position, buffer.cursor_position)
    return remove_selection_style(buffer.text, begin, buffer.copy_selection().text)


def test_a_drag_across_a_styled_path_in_the_transcript_copies_all_of_it():
    path = "~/.claude/projects/-Users-x/88cafe53-f56c-4b05.jsonl"
    output_field = create_output_field("", CLIStyleLexer())
    output_field.buffer.set_document(
        Document(f"\x1b[2mfile:\x1b[0m \x1b[1;37m{path}\x1b[0m\n"),
        bypass_readonly=True,
    )
    painted_start = len("file: ")
    assert _drag(output_field, 0, painted_start, painted_start + len(path)) == path
