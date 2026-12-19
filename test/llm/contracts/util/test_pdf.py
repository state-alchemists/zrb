"""PDF text extraction reads each page once."""

from unittest.mock import MagicMock, patch

from zrb.llm.contracts.util.pdf import extract_pdf_text


def _page(text: str | None) -> MagicMock:
    page = MagicMock()
    page.extract_text.return_value = text
    return page


def test_each_page_is_extracted_once_and_blank_pages_are_dropped():
    pages = [_page("one"), _page(""), _page(None), _page("two")]
    pdf = MagicMock()
    pdf.pages = pages
    pdf.__enter__.return_value = pdf

    with patch("pdfplumber.open", return_value=pdf):
        text = extract_pdf_text("any.pdf")

    assert text == "one\ntwo"
    assert [page.extract_text.call_count for page in pages] == [1, 1, 1, 1]


def test_a_pdf_without_text_gives_an_empty_string():
    pdf = MagicMock()
    pdf.pages = [_page("")]
    pdf.__enter__.return_value = pdf

    with patch("pdfplumber.open", return_value=pdf):
        assert extract_pdf_text("scan.pdf") == ""
