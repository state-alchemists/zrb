"""`Grep` reads only what it can usefully search, and stops when it has enough."""

import os
import re
from unittest.mock import patch

import pytest

from zrb.llm.capabilities.tool.file import search as search_mod
from zrb.llm.capabilities.tool.file import search_match as match_mod
from zrb.llm.capabilities.tool.file.search import (
    MAX_MATCHES_PER_FILE,
    get_file_matches,
    search_files,
)


def _no_ripgrep():
    return patch(
        "zrb.llm.capabilities.tool.file.search.shutil.which", return_value=None
    )


def test_a_binary_file_is_not_searched(tmp_path):
    binary = tmp_path / "blob.bin"
    binary.write_bytes(b"needle\0\x01\x02 needle")

    assert get_file_matches(str(binary), re.compile("needle")) == []


def test_an_oversized_file_is_skipped_unread(tmp_path):
    big = tmp_path / "big.txt"
    big.write_text("needle\n")

    with patch.object(match_mod, "MAX_SEARCH_FILE_BYTES", 3):
        assert get_file_matches(str(big), re.compile("needle")) == []


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs named pipes")
def test_a_fifo_is_skipped_instead_of_blocking(tmp_path):
    fifo = tmp_path / "pipe"
    os.mkfifo(fifo)

    assert get_file_matches(str(fifo), re.compile("needle")) == []


def test_matching_stops_at_the_per_file_cap(tmp_path):
    busy = tmp_path / "busy.txt"
    busy.write_text("needle\n" * (MAX_MATCHES_PER_FILE * 5))

    matches = get_file_matches(str(busy), re.compile("needle"))

    assert len(matches) == MAX_MATCHES_PER_FILE + 1
    assert matches[-1]["line_number"] == 0
    assert "TRUNCATED" in matches[-1]["line_content"]


def test_a_match_far_into_a_very_long_line_is_found(tmp_path):
    minified = tmp_path / "min.js"
    minified.write_text("x" * (match_mod.MAX_REGEX_LINE_LENGTH * 3 + 10) + "needle\n")

    matches = get_file_matches(str(minified), re.compile("needle"))

    assert [m["line_number"] for m in matches] == [1]


def test_a_match_across_a_window_edge_of_a_long_line_is_found(tmp_path):
    window = match_mod.MAX_REGEX_LINE_LENGTH
    line = "x" * (window - 3) + "needle" + "y" * (window * 2)
    path = tmp_path / "edge.js"
    path.write_text(line + "\n")

    assert get_file_matches(str(path), re.compile("needle"))


def test_an_end_anchor_only_matches_at_the_real_end_of_a_long_line(tmp_path):
    window = match_mod.MAX_REGEX_LINE_LENGTH
    inner = tmp_path / "inner.js"
    inner.write_text("x" * (window - 6) + "needle" + "y" * (window * 3) + "\n")
    final = tmp_path / "final.js"
    final.write_text("y" * (window * 3) + "needle\n")

    assert get_file_matches(str(inner), re.compile("needle$")) == []
    assert get_file_matches(str(final), re.compile("needle$"))


def test_long_line_matching_agrees_with_a_whole_line_search(tmp_path):
    import random

    rng = random.Random(3)
    window = match_mod.MAX_REGEX_LINE_LENGTH
    pattern = re.compile(r"ab+c")
    for _ in range(40):
        length = rng.randint(window // 2, window * 4)
        chars = ["x"] * length
        for _ in range(rng.randint(0, 3)):
            at = rng.randint(0, length - 4)
            chars[at : at + 3] = list("abc")
        line = "".join(chars)
        path = tmp_path / "line.txt"
        path.write_text(line + "\n")
        assert bool(get_file_matches(str(path), pattern)) == bool(pattern.search(line))


def test_ripgrep_results_stop_when_the_output_budget_is_full(tmp_path):
    """Files past the budget would only be truncated, so they are not read."""
    for i in range(30):
        (tmp_path / f"f{i:02}.txt").write_text("needle\n")
    scanned: list[str] = []
    real_get_file_matches = search_mod.get_file_matches

    def counting_get_file_matches(file_path, *args, **kwargs):
        scanned.append(file_path)
        return real_get_file_matches(file_path, *args, **kwargs)

    with (
        patch("zrb.llm.capabilities.tool.file.search.CFG") as cfg,
        patch.object(search_mod, "get_file_matches", counting_get_file_matches),
    ):
        cfg.LLM_MAX_OUTPUT_CHARS = 50
        result = search_files("needle", path=str(tmp_path))

    assert len(scanned) < 30
    assert "output budget" in str(result["warning"])


def test_os_walk_results_stop_when_the_output_budget_is_full(tmp_path):
    for i in range(30):
        (tmp_path / f"f{i:02}.txt").write_text("needle\n")

    with _no_ripgrep(), patch("zrb.llm.capabilities.tool.file.search.CFG") as cfg:
        cfg.LLM_MAX_OUTPUT_CHARS = 50
        result = search_files("needle", path=str(tmp_path))

    assert "output budget" in str(result["warning"])


def test_ripgrep_scan_honours_the_timeout(tmp_path):
    for i in range(5):
        (tmp_path / f"f{i}.txt").write_text("needle\n")
    # ripgrep itself runs outside the patched clock; the scan loop sees it expire.
    with patch("zrb.llm.capabilities.tool.file.search.time.time") as clock:
        clock.side_effect = [0.0] + [1000.0] * 50
        result = search_files("needle", path=str(tmp_path), timeout=5.0)

    assert "timed out" in str(result["warning"])


def test_a_skipped_binary_file_is_not_reported_as_no_match(tmp_path):
    (tmp_path / "blob.bin").write_bytes(b"needle\0\x01 needle")

    with _no_ripgrep():
        result = search_files("needle", path=str(tmp_path))

    assert "1 file(s) were not searched" in str(result["warning"])
    assert "a match in them is not reported" in str(result["warning"])


def test_a_skipped_oversized_file_is_not_reported_as_no_match(tmp_path):
    (tmp_path / "big.txt").write_text("needle\n")

    with _no_ripgrep(), patch.object(match_mod, "MAX_SEARCH_FILE_BYTES", 3):
        result = search_files("needle", path=str(tmp_path))

    assert "1 file(s) were not searched" in str(result["warning"])


def test_a_searched_file_with_no_match_carries_no_skip_warning(tmp_path):
    (tmp_path / "note.txt").write_text("nothing here\n")

    with _no_ripgrep():
        result = search_files("needle", path=str(tmp_path))

    assert "not searched" not in str(result.get("warning", ""))


def test_a_two_thousand_character_match_across_a_window_edge_is_found(tmp_path):
    window = match_mod.MAX_REGEX_LINE_LENGTH
    path = tmp_path / "wide.js"
    path.write_text("a" * (window - 300) + "x" * 2000 + "b\n")

    assert get_file_matches(str(path), re.compile("x{2000}"))


def test_a_file_with_a_window_searched_line_says_so(tmp_path):
    (tmp_path / "min.js").write_text("x" * (match_mod.MAX_REGEX_LINE_LENGTH + 5) + "\n")
    (tmp_path / "short.txt").write_text("hello\n")

    with _no_ripgrep():
        result = search_files("needle", path=str(tmp_path))

    assert "1 file(s) had lines over 16 KiB" in str(result["warning"])


def test_ordinary_lines_carry_no_window_warning(tmp_path):
    (tmp_path / "short.txt").write_text("hello\n")

    with _no_ripgrep():
        result = search_files("needle", path=str(tmp_path))

    assert "KiB" not in str(result.get("warning", ""))


def test_a_nul_byte_past_the_sniffed_head_marks_the_file_binary(tmp_path):
    (tmp_path / "late.bin").write_bytes(b"A" * 8192 + b"\0needle\n")

    with _no_ripgrep():
        result = search_files("needle", path=str(tmp_path))

    assert "1 file(s) were not searched" in str(result["warning"])
    assert not result.get("results")


def test_a_start_anchored_pattern_reaches_a_match_far_into_a_long_line(tmp_path):
    window = match_mod.MAX_REGEX_LINE_LENGTH
    path = tmp_path / "min.js"
    path.write_text("x" * (window * 3) + "needle\n")

    assert get_file_matches(str(path), re.compile("^.*needle"))
    assert get_file_matches(str(path), re.compile(r"\A.*needle"))


def test_a_start_anchor_still_fails_where_the_line_does_not_start_with_it(tmp_path):
    window = match_mod.MAX_REGEX_LINE_LENGTH
    path = tmp_path / "min.js"
    path.write_text("x" * (window * 3) + "needle\n")

    assert get_file_matches(str(path), re.compile("^needle")) == []


class _CountingPattern:
    """A pattern that counts how many searches it is asked to run."""

    def __init__(self, source):
        self.pattern = source
        self._compiled = re.compile(source)
        self.searches = 0

    def search(self, *args):
        self.searches += 1
        return self._compiled.search(*args)


def test_a_negated_class_or_escaped_caret_is_still_searched_in_windows(tmp_path):
    path = tmp_path / "min.js"
    path.write_text("x" * (match_mod.MAX_REGEX_LINE_LENGTH * 3) + "\n")
    for source in (r"[^a-z]+needle", r"a\^b"):
        counted = _CountingPattern(source)

        assert get_file_matches(str(path), counted) == []
        assert counted.searches > 1


def test_a_caret_inside_a_group_still_searches_the_whole_line_once(tmp_path):
    path = tmp_path / "min.js"
    path.write_text("x" * (match_mod.MAX_REGEX_LINE_LENGTH * 3) + "\n")
    counted = _CountingPattern(r"(?:^|,)needle")

    assert get_file_matches(str(path), counted) == []
    assert counted.searches == 1


def test_a_file_that_grew_past_the_limit_after_the_check_is_skipped(tmp_path):
    path = tmp_path / "log.txt"
    path.write_text("needle\n" * 40)
    notes = match_mod.FileScanNotes()

    with patch.object(match_mod, "MAX_SEARCH_FILE_BYTES", 100):
        matches = get_file_matches(
            str(path), re.compile("needle"), prechecked=True, notes=notes
        )

    assert matches == [] and notes.grew


def test_a_file_that_grew_is_counted_as_not_searched(tmp_path):
    (tmp_path / "log.txt").write_text("needle\n" * 40)

    with _no_ripgrep(), patch.object(match_mod, "MAX_SEARCH_FILE_BYTES", 100):
        with patch.object(search_mod, "is_searchable_file", return_value=True):
            result = search_files("needle", path=str(tmp_path))

    assert "1 file(s) were not searched" in str(result["warning"])


def test_carriage_return_line_endings_still_split_lines(tmp_path):
    path = tmp_path / "old_mac.txt"
    path.write_bytes(b"alpha\rneedle\r\nomega\n")

    matches = get_file_matches(str(path), re.compile("needle"))

    assert [m["line_number"] for m in matches] == [2]
