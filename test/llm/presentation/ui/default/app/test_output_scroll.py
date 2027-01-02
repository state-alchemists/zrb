"""Verify output-pane tail following and scrolling."""

from types import SimpleNamespace
from typing import Any

from prompt_toolkit.data_structures import Point
from prompt_toolkit.lexers import SimpleLexer
from prompt_toolkit.mouse_events import MouseButton, MouseEvent, MouseEventType

from zrb.llm.presentation.ui.default.app.follow import OutputFollow, is_at_last_line
from zrb.llm.presentation.ui.default.app.keybinding import page_output
from zrb.llm.presentation.ui.default.app.layout import create_output_field


def _scroll(text_area, event_type):
    event = MouseEvent(
        position=Point(x=0, y=0),
        event_type=event_type,
        button=MouseButton.NONE,
        modifiers=frozenset(),
    )
    text_area.control.mouse_handler(event)


def _at_last_line(text_area) -> bool:
    doc = text_area.buffer.document
    return doc.cursor_position_row >= doc.line_count - 1


def test_wheel_up_leaves_last_line_then_wheel_down_returns():
    # Arrange: a multi-line output, cursor parked at the end (follow mode).
    text_area = create_output_field(
        "\n".join(f"L{i}" for i in range(10)), SimpleLexer()
    )
    assert _at_last_line(text_area)

    # Act + Assert: wheel up moves the cursor off the last line (freezes follow).
    _scroll(text_area, MouseEventType.SCROLL_UP)
    assert not _at_last_line(text_area)

    # Act + Assert: wheeling back down lands on the last line again (resumes).
    _scroll(text_area, MouseEventType.SCROLL_DOWN)
    _scroll(text_area, MouseEventType.SCROLL_DOWN)
    assert _at_last_line(text_area)


def test_the_wheel_tells_the_follow_state_where_the_reader_went():
    follow = OutputFollow()
    text_area = create_output_field(
        "\n".join(f"L{i}" for i in range(10)), SimpleLexer(), follow=follow
    )
    assert follow.following

    _scroll(text_area, MouseEventType.SCROLL_UP)
    assert not follow.following

    _scroll(text_area, MouseEventType.SCROLL_DOWN)
    _scroll(text_area, MouseEventType.SCROLL_DOWN)
    assert follow.following


def test_paging_tells_the_follow_state_where_the_reader_went():
    follow = OutputFollow()
    text_area = create_output_field(
        "\n".join(f"L{i}" for i in range(40)), SimpleLexer(), follow=follow
    )
    event: Any = SimpleNamespace(
        app=SimpleNamespace(
            output=SimpleNamespace(
                get_size=lambda: SimpleNamespace(rows=10),
            )
        )
    )

    page_output(text_area, event, -1, follow)
    assert not follow.following

    page_output(text_area, event, 1, follow)
    assert follow.following  # one screen down lands on the last line again

    page_output(text_area, event, -1, follow)
    page_output(text_area, event, -1, follow)
    page_output(text_area, event, 1, follow)
    assert not follow.following  # two screens up, one down: still short of the tail


def test_a_pane_with_no_follow_state_still_scrolls():
    # The field is built before any UI exists that could ask; scrolling it must
    # not need one.
    text_area = create_output_field(
        "\n".join(f"L{i}" for i in range(10)), SimpleLexer()
    )
    _scroll(text_area, MouseEventType.SCROLL_UP)
    assert not _at_last_line(text_area)


def test_is_at_last_line_reads_the_cursor_not_the_row_index():
    assert is_at_last_line(create_output_field("one\ntwo", SimpleLexer()))
    text_area = create_output_field("one\ntwo", SimpleLexer())
    text_area.buffer.cursor_position = 0
    assert not is_at_last_line(text_area)


def test_a_reader_scrolled_up_is_not_followed_on_the_next_append(editing_ui):
    field = editing_ui.output_field
    field.text = "one\ntwo\nthree\n"
    field.buffer.cursor_position = 0  # the reader is at the top

    editing_ui.append_to_output("four")

    assert editing_ui.output_follow.following is False
    assert field.buffer.cursor_position == 0


def test_a_reader_on_the_tail_keeps_following_the_append(editing_ui):
    field = editing_ui.output_field
    field.text = "one\n"
    field.buffer.cursor_position = len(field.text)

    editing_ui.append_to_output("two")

    assert editing_ui.output_follow.following is True
    assert field.buffer.cursor_position == len(field.text)


def _tail_text(lines: int = 10) -> str:
    return "\n".join(f"L{i}" for i in range(lines))


def test_an_append_behind_the_reader_is_unseen_until_they_reach_it():
    follow = OutputFollow()
    text_area = create_output_field(_tail_text(), SimpleLexer(), follow=follow)
    text_area.buffer.cursor_position = 0

    follow.record_append(was_at_tail=False)

    assert follow.has_unseen_below(text_area)
    text_area.buffer.cursor_position = len(text_area.text)
    assert not follow.has_unseen_below(text_area)


def test_an_append_the_reader_was_at_the_tail_for_is_seen():
    follow = OutputFollow()

    follow.record_append(was_at_tail=True)

    assert follow.following
    assert not follow.unseen


def test_reaching_the_tail_by_wheel_clears_the_unseen_flag():
    follow = OutputFollow()
    text_area = create_output_field(_tail_text(), SimpleLexer(), follow=follow)
    _scroll(text_area, MouseEventType.SCROLL_UP)
    follow.record_append(was_at_tail=False)

    _scroll(text_area, MouseEventType.SCROLL_DOWN)
    _scroll(text_area, MouseEventType.SCROLL_DOWN)

    assert not follow.unseen


def test_resume_clears_the_unseen_flag():
    follow = OutputFollow()
    follow.record_append(was_at_tail=False)

    follow.resume()

    assert follow.following
    assert not follow.unseen


def test_jump_to_tail_moves_the_reader_and_follows_again():
    follow = OutputFollow()
    text_area = create_output_field(_tail_text(), SimpleLexer(), follow=follow)
    text_area.buffer.cursor_position = 0
    follow.record_append(was_at_tail=False)

    follow.jump_to_tail(text_area)

    assert is_at_last_line(text_area)
    assert follow.following
    assert not follow.unseen


def test_a_second_append_behind_the_reader_keeps_the_flag(editing_ui):
    field = editing_ui.output_field
    field.text = "one\ntwo\nthree\n"
    field.buffer.cursor_position = 0

    editing_ui.append_to_output("four")
    editing_ui.append_to_output("five")

    assert editing_ui.output_follow.unseen


def test_an_append_at_the_tail_leaves_nothing_unseen(editing_ui):
    field = editing_ui.output_field
    field.text = "one\n"
    field.buffer.cursor_position = len(field.text)

    editing_ui.append_to_output("two")

    assert not editing_ui.output_follow.unseen


def test_restoring_the_main_transcript_off_its_tail_shows_what_arrived_parked():
    follow = OutputFollow()
    text_area = create_output_field(_tail_text(), SimpleLexer(), follow=follow)
    text_area.buffer.cursor_position = 0
    follow.park_main(text_area)
    text_area.buffer.cursor_position = len(text_area.text)  # the sub-agent's pane
    follow.record_parked_append()

    follow.restore_main(text_area)

    assert follow.unseen
    assert not follow.following
    assert text_area.buffer.cursor_position == 0  # back where they were reading


def test_restoring_the_main_transcript_on_its_tail_follows_what_it_grew_to():
    follow = OutputFollow()
    text_area = create_output_field(_tail_text(), SimpleLexer(), follow=follow)
    follow.park_main(text_area)
    text_area.text = _tail_text(12)
    text_area.buffer.cursor_position = 0  # the sub-agent's pane
    follow.record_parked_append()

    follow.restore_main(text_area)

    assert not follow.unseen
    assert follow.following
    assert is_at_last_line(text_area)


def test_restoring_a_transcript_that_did_not_grow_leaves_nothing_unseen():
    follow = OutputFollow()
    text_area = create_output_field(_tail_text(), SimpleLexer(), follow=follow)
    text_area.buffer.cursor_position = 0
    follow.park_main(text_area)

    follow.restore_main(text_area)

    assert not follow.unseen


def test_parking_carries_an_unseen_flag_over_and_hides_the_pill_meanwhile():
    follow = OutputFollow()
    text_area = create_output_field(_tail_text(), SimpleLexer(), follow=follow)
    text_area.buffer.cursor_position = 0
    follow.record_append(was_at_tail=False)

    follow.park_main(text_area)
    assert not follow.unseen  # the sub-agent's pane is on screen
    follow.restore_main(text_area)

    assert follow.unseen
