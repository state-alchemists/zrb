"""The row under the transcript: a pill while output waits below the view."""

from prompt_toolkit.data_structures import Point
from prompt_toolkit.formatted_text import to_formatted_text
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.lexers import SimpleLexer
from prompt_toolkit.mouse_events import MouseButton, MouseEvent, MouseEventType
from prompt_toolkit.widgets import TextArea

from zrb.llm.presentation.ui.default.app.follow import OutputFollow, is_at_last_line
from zrb.llm.presentation.ui.default.app.layout import (
    create_layout,
    create_output_field,
)


def _build(follow: OutputFollow | None):
    output_field = create_output_field(
        "\n".join(f"L{i}" for i in range(10)), SimpleLexer(), follow=follow
    )
    layout = create_layout(
        "title",
        "jargon",
        TextArea(),
        output_field,
        lambda: "i",
        lambda: "s",
        follow=follow,
    )
    children = layout.container.content.children
    pill = children[children.index(output_field.window) + 1]
    return output_field, pill


def _fragments(pill):
    assert isinstance(pill.content, FormattedTextControl)
    return to_formatted_text(pill.content.text)


def _click(fragment):
    event = MouseEvent(
        position=Point(x=0, y=0),
        event_type=MouseEventType.MOUSE_UP,
        button=MouseButton.LEFT,
        modifiers=frozenset(),
    )
    return fragment[2](event)


def test_the_row_is_blank_while_the_reader_follows_the_tail():
    _, pill = _build(OutputFollow())

    assert _fragments(pill) == []
    assert pill.height is not None


def test_the_row_shows_the_pill_when_output_waits_below_the_reader():
    follow = OutputFollow()
    output_field, pill = _build(follow)
    output_field.buffer.cursor_position = 0
    follow.record_append(was_at_tail=False)

    text = "".join(part[1] for part in _fragments(pill))

    assert "New output" in text
    assert "Ctrl+End" in text


def test_the_pill_goes_when_the_reader_gets_back_to_the_tail():
    follow = OutputFollow()
    output_field, pill = _build(follow)
    output_field.buffer.cursor_position = 0
    follow.record_append(was_at_tail=False)

    output_field.buffer.cursor_position = len(output_field.text)

    assert _fragments(pill) == []


def test_clicking_the_pill_jumps_to_the_tail_and_follows_again():
    follow = OutputFollow()
    output_field, pill = _build(follow)
    output_field.buffer.cursor_position = 0
    follow.record_append(was_at_tail=False)

    _click(_fragments(pill)[0])

    assert is_at_last_line(output_field)
    assert follow.following
    assert _fragments(pill) == []


def test_only_a_click_release_jumps():
    follow = OutputFollow()
    output_field, pill = _build(follow)
    output_field.buffer.cursor_position = 0
    follow.record_append(was_at_tail=False)
    press = MouseEvent(
        position=Point(x=0, y=0),
        event_type=MouseEventType.MOUSE_DOWN,
        button=MouseButton.LEFT,
        modifiers=frozenset(),
    )

    assert _fragments(pill)[0][2](press) is NotImplemented
    assert not is_at_last_line(output_field)


def test_a_layout_without_follow_state_keeps_a_blank_spacer():
    output_field, pill = _build(None)

    assert pill.height is not None
    assert not isinstance(pill.content, FormattedTextControl)
