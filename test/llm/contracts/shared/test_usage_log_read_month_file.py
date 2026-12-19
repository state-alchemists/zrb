"""A month file is filtered line by line, never loaded whole."""

from unittest.mock import patch

from zrb.llm.contracts.shared.usage_log.store import read_month_file


def test_reading_a_month_file_streams_lines_instead_of_loading_the_file(tmp_path):
    """A big log is filtered line by line: `readlines()` would hold it all in RAM."""

    class _LinesOnly:
        def __init__(self, lines):
            self._lines = lines

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def __iter__(self):
            return iter(self._lines)

        def readlines(self):
            raise AssertionError("the whole file must not be loaded at once")

    path = tmp_path / "2026-12.jsonl"
    path.write_text("keep\nskip\nkeep\n", encoding="utf-8")
    with patch(
        "zrb.llm.contracts.shared.usage_log.store.open",
        lambda *a, **k: _LinesOnly(["keep\n", "skip\n", "keep\n"]),
        create=True,
    ):
        records = read_month_file(
            str(path),
            parse=lambda line: line.strip(),
            select=lambda record: record == "keep",
        )
    assert records == ["keep", "keep"]


def test_a_read_that_fails_part_way_keeps_the_records_before_the_failure(tmp_path):
    path = tmp_path / "2026-12.jsonl"
    path.write_text("one\ntwo\nthree\n", encoding="utf-8")
    seen: list[str] = []

    def parse(line: str):
        seen.append(line.strip())
        if len(seen) == 3:
            raise OSError("disk went away")
        return line.strip()

    assert read_month_file(str(path), parse, lambda record: True) == ["one", "two"]
