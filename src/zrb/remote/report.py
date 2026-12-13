"""The shapes a remote run's results take: a table, a CSV, or a rendered grid.

Headers and rows arrive already built, so nothing here knows what was run.
`render_table` is the one that writes to the terminal."""

import csv
import io
import sys
from collections.abc import Sequence

Rows = Sequence[Sequence[str]]


def create_markdown_table(headers: Sequence[str], rows: Rows) -> str:
    """Raw GitHub-flavoured markdown; newlines in a cell become `<br>`."""

    def cell(text: str) -> str:
        return text.replace("|", "\\|").replace("\n", "<br>")

    lines = [
        "| " + " | ".join(cell(h) for h in headers) + " |",
        "|" + "|".join("---" for _ in headers) + "|",
    ]
    lines += ["| " + " | ".join(cell(c) for c in row) + " |" for row in rows]
    return "\n".join(lines)


_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def create_csv(headers: Sequence[str], rows: Rows) -> str:
    """RFC 4180 CSV; the `csv` module quotes commas, quotes and newlines.

    A cell a spreadsheet would read as a formula (a leading `=`, `+`, `-`, `@`,
    tab or CR) gets a leading `'`, since command output is untrusted and the
    result is meant to be pasted into a spreadsheet.
    """

    def safe(cell: str) -> str:
        return "'" + cell if cell.startswith(_FORMULA_PREFIXES) else cell

    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow([safe(h) for h in headers])
    writer.writerows([safe(c) for c in row] for row in rows)
    return buffer.getvalue().rstrip("\n")


def render_table(headers: Sequence[str], rows: Rows) -> str:
    """The same table drawn by rich; colored only when stdout is a terminal."""
    from rich.console import Console  # lazy: heavy third-party deferral
    from rich.table import Table  # lazy: heavy third-party deferral

    table = Table(show_lines=True)
    for header in headers:
        table.add_column(header)
    for row in rows:
        table.add_row(*row)
    buffer = io.StringIO()
    Console(file=buffer, force_terminal=sys.stdout.isatty()).print(table)
    return buffer.getvalue().rstrip()
