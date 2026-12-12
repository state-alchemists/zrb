"""The output pane's ceiling: past it the oldest half goes, with one marker.

Every appended chunk re-sets the whole document, so the pane's cost is the
length of the transcript. These tests pin the valve that keeps a pathological
buffer from deciding how long each repaint takes — and the bookkeeping that
has to move with the head when it goes.
"""

import pytest

from zrb.llm.contracts.shared.output_chunk import CollapsibleBlockSource
from zrb.llm.presentation.ui.default import output as output_module

# A ceiling small enough to cross in a handful of appends, and a line long
# enough that the count of trimmed lines is worth reading back off the marker.
_LINE = "x" * 20
_CEILING = 200


@pytest.fixture
def ceiling(monkeypatch):
    monkeypatch.setattr(output_module, "_OUTPUT_TRIM_CHARS", _CEILING)
    return _CEILING


def _append_lines(ui, start: int, stop: int) -> None:
    for index in range(start, stop):
        ui.append_to_output(f"{index:03d} {_LINE}")


def _trimmed_count(text: str) -> int:
    """The number of lines the marker claims to have dropped."""
    counted = text.split(" earlier lines trimmed")[0].rsplit("… ", 1)[-1]
    return int(counted.replace(",", ""))


def test_a_short_transcript_is_kept_whole(ceiling, editing_ui):
    _append_lines(editing_ui, 0, 3)
    text = editing_ui.output_field.text
    assert "trimmed" not in text
    assert "000 " in text


def test_a_transcript_past_the_ceiling_drops_its_oldest_half(ceiling, editing_ui):
    _append_lines(editing_ui, 0, 40)
    text = editing_ui.output_field.text
    assert text.startswith("… ")
    assert len(text) <= ceiling
    assert "039 " in text
    assert "000 " not in text


def test_the_marker_says_how_many_lines_went_and_where_to_find_them(
    ceiling, editing_ui
):
    _append_lines(editing_ui, 0, 40)
    text = editing_ui.output_field.text
    assert _trimmed_count(text) > 0
    assert "/load re-reads the conversation from history" in text


def test_a_block_inside_the_trimmed_head_is_forgotten(ceiling, editing_ui):
    editing_ui.append_to_output("head\n")
    start = len(editing_ui.output_field.text)
    editing_ui.append_to_output("a folded tool result\n")
    end = len(editing_ui.output_field.text)
    source = CollapsibleBlockSource("collapsed", "full")
    editing_ui.rendered_blocks.append([start, end, source, None])
    _append_lines(editing_ui, 0, 40)
    assert editing_ui.rendered_blocks == []


def test_a_block_after_the_cut_keeps_its_own_text(ceiling, editing_ui):
    _append_lines(editing_ui, 0, 10)  # the buffer has crossed the ceiling once
    editing_ui.append_to_output("FOLD-ME\n")
    text = editing_ui.output_field.text
    start = text.rfind("FOLD-ME")
    source = CollapsibleBlockSource("collapsed", "full")
    editing_ui.rendered_blocks.append([start, start + len("FOLD-ME"), source, None])
    editing_ui.append_to_output("999 " + "y" * 120)  # a second trim, cut before it
    assert len(editing_ui.rendered_blocks) == 1
    block = editing_ui.rendered_blocks[0]
    assert editing_ui.output_field.text[block[0] : block[1]] == "FOLD-ME"


def test_a_reader_scrolled_up_keeps_their_place(monkeypatch, editing_ui):
    monkeypatch.setattr(output_module, "_OUTPUT_TRIM_CHARS", 400)
    _append_lines(editing_ui, 0, 12)  # 300 chars: under the ceiling, no trim yet
    text = editing_ui.output_field.text
    assert len(text) == 300
    # The newline before the last line that has text on it: on it, but not at
    # the tail, which is what "scrolled up" means to the append path.
    cursor = text.rstrip("\n").rfind("\n")
    editing_ui.output_field.buffer.cursor_position = cursor
    suffix = text[cursor:]
    editing_ui.append_to_output("999 " + "y" * 120)  # one trim, cut below the reader
    new_text = editing_ui.output_field.text
    assert suffix in new_text  # the line being read survived the trim
    assert new_text[editing_ui.output_field.buffer.cursor_position :].startswith(suffix)
