"""What `Edit` reports for `count` (`zrb/llm/capabilities/tool/file/edit.py`)."""

import asyncio
from unittest.mock import AsyncMock, patch

import pytest

from zrb.llm.capabilities.tool.file import replace_in_file


@pytest.fixture(autouse=True)
def _no_real_lsp_server():
    with patch(
        "zrb.llm.capabilities.tool.file.post_write_check.lsp_manager.get_diagnostics",
        new=AsyncMock(return_value={"found": False, "diagnostics": []}),
    ):
        yield


def _edit(path, count):
    return asyncio.run(replace_in_file(str(path), "a", "b", count=count))


@pytest.mark.parametrize("count", [-1, -2, -10])
def test_a_negative_count_replaces_every_match_and_reports_them_all(tmp_path, count):
    target = tmp_path / "f.txt"
    target.write_text("a a a", encoding="utf-8")

    result = _edit(target, count)

    assert target.read_text(encoding="utf-8") == "b b b"
    assert "(3 replacement(s))" in result


@pytest.mark.parametrize("count", [3, 5])
def test_a_count_covering_every_match_replaces_them_all(tmp_path, count):
    target = tmp_path / "f.txt"
    target.write_text("a a a", encoding="utf-8")

    result = _edit(target, count)

    assert target.read_text(encoding="utf-8") == "b b b"
    assert "(3 replacement(s))" in result


def test_count_one_on_a_unique_match_replaces_it(tmp_path):
    target = tmp_path / "f.txt"
    target.write_text("a c", encoding="utf-8")

    result = _edit(target, 1)

    assert target.read_text(encoding="utf-8") == "b c"
    assert "(1 replacement(s))" in result


@pytest.mark.parametrize("count", [1, 2])
def test_a_count_below_the_matches_is_refused_and_writes_nothing(tmp_path, count):
    target = tmp_path / "f.txt"
    target.write_text("a a a", encoding="utf-8")

    result = _edit(target, count)

    assert target.read_text(encoding="utf-8") == "a a a"
    assert result.startswith("Error: this edit was not applied")
    assert "matches 3 places" in result
    assert f"count={count}" in result


def test_the_refusal_names_the_line_of_each_match(tmp_path):
    target = tmp_path / "f.py"
    source = "x = 1\ntimeout = 5\ny = 2\n\ntimeout = 5\n"
    target.write_text(source, encoding="utf-8")

    result = asyncio.run(
        replace_in_file(str(target), "timeout = 5\n", "timeout = 9\n", count=1)
    )

    assert target.read_text(encoding="utf-8") == source
    assert "(lines 2, 5)" in result


def test_the_refusal_counts_lines_in_a_crlf_file(tmp_path):
    target = tmp_path / "f.txt"
    target.write_bytes(b"a\r\nz\r\na\r\n")

    result = _edit(target, 1)

    assert "(lines 1, 3)" in result
