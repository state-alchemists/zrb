"""A streamed chunk reaches a real prompt_toolkit buffer unchanged.

The pane hands its buffer a `TranscriptDocument` (no shared-cache lookup, so no
hash of the whole transcript per chunk). The buffer must end up with the same
text, the same cursor, and the same lines it would have had from a stock
`Document`, and follow-the-tail must still decide from the cursor.
"""

from unittest.mock import MagicMock

import pytest
from prompt_toolkit.buffer import Buffer
from prompt_toolkit.document import Document

from zrb.llm.contracts.shared.output_chunk import CollapsibleBlockSource
from zrb.llm.presentation.ui.default.app.lexer import CLIStyleLexer
from zrb.llm.presentation.ui.default.output_document import TranscriptDocument

from .test_output_collapse import MockOutputUI


class _RealBufferUI(MockOutputUI):
    """`MockOutputUI` whose transcript pane is a real read-only buffer."""

    def __init__(self):
        super().__init__()
        self.buffer = Buffer(read_only=True)
        field = MagicMock()
        field.buffer = self.buffer
        type(field).text = property(lambda _: self.buffer.text)
        self._output_field = field

    def document(self) -> Document:
        return self.buffer.document


@pytest.fixture
def real_ui():
    return _RealBufferUI()


def test_a_transcript_document_reads_like_a_stock_document():
    text = "alpha\nbeta\n\ngamma"
    stock = Document(text, cursor_position=8)
    ours = TranscriptDocument(text, 8)
    assert ours.text == stock.text
    assert ours.cursor_position == stock.cursor_position
    assert list(ours.lines) == list(stock.lines)
    assert ours.cursor_position_row == stock.cursor_position_row
    assert ours.cursor_position_col == stock.cursor_position_col
    assert ours.line_count == stock.line_count
    assert ours.current_line == stock.current_line
    assert ours.selection is None


def test_a_transcript_document_lexes_like_a_stock_document():
    text = "\x1b[1mbold\x1b[0m\nplain\n\x1b[31mred"
    lexer = CLIStyleLexer()
    stock = lexer.lex_document(Document(text))
    ours = CLIStyleLexer().lex_document(TranscriptDocument(text, len(text)))
    assert [ours(row) for row in range(3)] == [stock(row) for row in range(3)]


def test_a_read_only_buffer_takes_the_document_and_keeps_its_cursor():
    buffer = Buffer(read_only=True)
    buffer.set_document(TranscriptDocument("one\ntwo", 2), bypass_readonly=True)
    assert buffer.text == "one\ntwo"
    assert buffer.cursor_position == 2
    assert buffer.document.current_line == "one"


def test_streamed_chunks_build_the_same_text_as_one_write(real_ui):
    chunks = ["Hel", "lo ", "wor", "ld\n", "- item ", "two\n", "tail"]
    for chunk in chunks:
        real_ui.append_to_output(chunk, end="")
    assert real_ui.buffer.text == "".join(chunks)


def test_the_cursor_follows_the_tail_while_the_reader_is_there(real_ui):
    for chunk in ("a\n", "b\n", "c"):
        real_ui.append_to_output(chunk, end="")
        assert real_ui.buffer.cursor_position == len(real_ui.buffer.text)
        assert real_ui.output_part.output_follow.following is True


def test_a_reader_scrolled_up_is_left_where_they_are(real_ui):
    real_ui.append_to_output("first\nsecond\nthird\n", end="")
    real_ui.buffer.cursor_position = 2
    for chunk in ("more ", "text\n", "again"):
        real_ui.append_to_output(chunk, end="")
    assert real_ui.buffer.cursor_position == 2
    assert real_ui.output_part.output_follow.following is False
    assert real_ui.buffer.text.endswith("more text\nagain")


def test_rendered_blocks_and_toggles_land_in_the_buffer(real_ui):
    real_ui.append_to_output("before\n", end="")
    real_ui.output_part.append_toggle_block("collapsed", "full body")
    real_ui.append_to_output("after\n", end="")
    assert real_ui.buffer.text.startswith("before\n")
    assert "collapsed" in real_ui.buffer.text
    block = real_ui.rendered_blocks[0]
    source = block[2]
    assert isinstance(source, CollapsibleBlockSource)
    cursor = block[0]
    real_ui.buffer.cursor_position = cursor
    assert real_ui.output_part.toggle_collapsible_block_at_cursor() is True
    assert "full body" in real_ui.buffer.text
    assert "collapsed" not in real_ui.buffer.text


def test_set_output_text_keeps_the_cursor_at_the_tail_it_was_at(real_ui):
    real_ui.output_part.set_output_text("abc\ndef")
    assert real_ui.buffer.cursor_position == 7
    real_ui.buffer.cursor_position = 1
    real_ui.output_part.set_output_text("xyz\nuvw\nrst")
    assert real_ui.buffer.cursor_position == 1
    assert real_ui.buffer.text == "xyz\nuvw\nrst"


def test_a_trim_through_a_real_buffer_moves_the_cursor_with_the_text(
    real_ui, monkeypatch
):
    from zrb.llm.presentation.ui.default import output as output_module

    monkeypatch.setattr(output_module, "_MIN_TRIM_CHARS", 0)
    monkeypatch.setenv("ZRB_LLM_UI_TRANSCRIPT_MAX_CHARS", "300")
    for index in range(30):
        real_ui.append_to_output(f"{index:03d} " + "x" * 20)
    text = real_ui.buffer.text
    assert text.startswith("… ")
    assert len(text) <= 300
    assert real_ui.buffer.cursor_position == len(text)


def test_without_prompt_toolkits_private_cache_it_is_a_plain_document(monkeypatch):
    from zrb.llm.presentation.ui.default import output_document

    monkeypatch.setattr(output_document, "_DocumentCache", None)
    document = TranscriptDocument("one\ntwo", 5)
    assert document.text == "one\ntwo"
    assert document.cursor_position == 5
    assert document.lines == Document("one\ntwo", 5).lines
