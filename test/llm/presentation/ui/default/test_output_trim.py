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


def _set_ceiling(monkeypatch, chars: int) -> None:
    """Set `LLM_UI_TRANSCRIPT_MAX_CHARS`, lowering the floor under it so the
    ceiling is small enough to cross in a handful of appends."""
    monkeypatch.setattr(output_module, "_MIN_TRIM_CHARS", 0)
    monkeypatch.setenv("ZRB_LLM_UI_TRANSCRIPT_MAX_CHARS", str(chars))


@pytest.fixture
def ceiling(monkeypatch):
    _set_ceiling(monkeypatch, _CEILING)
    return _CEILING


def _append_lines(ui, start: int, stop: int) -> None:
    for index in range(start, stop):
        ui.append_to_output(f"{index:03d} {_LINE}")


def _trimmed_count(text: str) -> int:
    """The number of lines the marker claims to have dropped."""
    counted = text.split(" earlier line")[0].rsplit("… ", 1)[-1]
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
    _set_ceiling(monkeypatch, 400)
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


def test_a_live_line_inside_the_trimmed_head_reopens_at_the_tail(ceiling, editing_ui):
    """Its span names text that is gone; the next update must not splice there."""
    editing_ui.update_shell_output("k", "echo one")
    _append_lines(editing_ui, 0, 40)  # the line's own text is trimmed away
    before = editing_ui.output_field.text
    editing_ui.update_shell_output("k", "echo again")
    after = editing_ui.output_field.text
    assert after.startswith(before)  # a fresh line at the tail, nothing spliced
    assert after.endswith("echo again")
    assert after.count("echo again") == 1


def test_a_block_the_cut_runs_through_is_closed(ceiling, editing_ui):
    """A collapse after the trim cannot reach back into the removed head."""
    editing_ui.mark_text_block_start()
    editing_ui.append_to_output("streamed prose\n")
    _append_lines(editing_ui, 0, 40)
    assert editing_ui.collapse_text_block("collapsed", "full") is False


def test_a_viewed_buffer_is_shown_whole_and_the_main_blocks_survive(
    ceiling, editing_ui
):
    """A sub-agent's buffer is not the text the main transcript's spans index."""
    editing_ui.append_to_output("main line\n")
    start = len(editing_ui.output_field.text)
    editing_ui.append_to_output("a folded line\n")
    end = len(editing_ui.output_field.text)
    source = CollapsibleBlockSource("collapsed", "full")
    editing_ui.rendered_blocks.append([start, end, source, None])
    oversized_view = "z" * 500
    editing_ui.set_output_text(oversized_view)
    assert editing_ui.output_field.text == oversized_view
    assert len(editing_ui.rendered_blocks) == 1


def test_a_newline_free_head_is_counted_as_the_line_it_is(ceiling, editing_ui):
    """A minified or base64-like stream is one line, not zero."""
    editing_ui.append_to_output("z" * 500)
    text = editing_ui.output_field.text
    assert "1 earlier line trimmed" in text


def test_reset_transcript_empties_the_pane_and_forgets_what_it_tracked(editing_ui):
    """`/clear`: the text, the folds on it and the open block all go."""
    _append_lines(editing_ui, 0, 5)
    editing_ui.append_toggle_block("collapsed", "full")
    editing_ui.rendered_blocks.append([0, 3, "source", lambda *_: "x"])
    editing_ui.reset_transcript()
    assert editing_ui.output_field.text == ""
    assert editing_ui.rendered_blocks == []


def test_text_appended_after_a_reset_starts_the_pane_over(editing_ui):
    _append_lines(editing_ui, 0, 5)
    editing_ui.reset_transcript()
    editing_ui.append_to_output("fresh")
    assert editing_ui.output_field.text.strip() == "fresh"


def test_the_ceiling_is_the_configured_setting(monkeypatch, editing_ui):
    _set_ceiling(monkeypatch, 1_000)
    _append_lines(editing_ui, 0, 40)  # 920 chars: still whole
    assert "trimmed" not in editing_ui.output_field.text
    _append_lines(editing_ui, 40, 50)
    assert editing_ui.output_field.text.startswith("… ")


def test_a_ceiling_below_the_floor_reads_as_the_floor(monkeypatch, editing_ui):
    """A mistyped 0 must not trim the pane on every chunk."""
    monkeypatch.setenv("ZRB_LLM_UI_TRANSCRIPT_MAX_CHARS", "0")
    _append_lines(editing_ui, 0, 40)
    assert "trimmed" not in editing_ui.output_field.text
