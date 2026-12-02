from __future__ import annotations

import re
from collections.abc import Generator
from contextlib import contextmanager, nullcontext
from typing import TYPE_CHECKING

from zrb.util.cli.ansi import strip_trailing_padding
from zrb.util.cli.latex_math import convert_math_to_unicode
from zrb.util.cli.mermaid_diagram import convert_mermaid_to_art

if TYPE_CHECKING:
    from rich.console import Console, ConsoleOptions, RenderResult
    from rich.theme import Theme


@contextmanager
def _row_lined_tables() -> Generator[None]:
    """Give every markdown table a rule between its rows.

    Rich's `Markdown` builds a table with `box.SIMPLE` — a header rule and
    nothing between the rows — and offers no way to ask for more, so the class
    it names is swapped for the block and put back after it. The box is
    `SIMPLE` with its row rule filled in: the same shape, still no outer edges.
    """
    # lazy: heavy third-party
    from rich import box
    from rich import markdown as rich_markdown
    from rich.table import Table

    row_lined_box = box.Box(
        "    \n"  # top
        "    \n"  # head
        " ── \n"  # head row
        "    \n"  # mid
        " ── \n"  # row: the one line SIMPLE leaves blank
        " ── \n"  # foot row
        "    \n"  # foot
        "    "  # bottom
    )

    class _RowLinedTable(Table):
        # Set at render rather than in `__init__`: the only thing this class
        # has to change is what the table draws, not what it can be built with.
        def __rich_console__(
            self, console: "Console", options: "ConsoleOptions"
        ) -> "RenderResult":
            self.box = row_lined_box
            self.show_lines = True
            yield from super().__rich_console__(console, options)

    setattr(rich_markdown, "Table", _RowLinedTable)
    try:
        yield
    finally:
        # The class rich ships, not whatever stood here when the block opened:
        # two renders may overlap, and the other block's swap must not become
        # permanent if it exits first.
        setattr(rich_markdown, "Table", Table)


def render_markdown(
    markdown_text: str, width: int | None = None, theme: "Theme | None" = None
) -> str:
    """
    Renders Markdown to a string, ensuring link URLs are visible.
    """
    # lazy: heavy third-party
    from rich.console import Console
    from rich.markdown import Markdown
    from rich.theme import Theme

    from zrb.config.config import (
        CFG,  # lazy: zrb internal (heavy via transitive — CFG composes 15 mixins)
    )

    if CFG.LLM_UI_MARKDOWN_MATH_ENABLED:
        markdown_text = convert_math_to_unicode(markdown_text)
    if CFG.LLM_UI_MARKDOWN_MERMAID_ENABLED:
        markdown_text = convert_mermaid_to_art(markdown_text, width=width)

    if theme is None:
        theme = Theme(
            {
                "markdown.link": CFG.LLM_UI_STYLE_MARKDOWN_LINK,
                "markdown.link_url": CFG.LLM_UI_STYLE_MARKDOWN_LINK_URL,
                # Headers/code blocks are themeable too (see config/theme.py).
                "markdown.h1": CFG.LLM_UI_STYLE_MARKDOWN_H1,
                "markdown.code": CFG.LLM_UI_STYLE_MARKDOWN_CODE,
            }
        )

    console = Console(width=width, theme=theme, force_terminal=True)
    markdown = Markdown(markdown_text, hyperlinks=False)
    table_lines = (
        _row_lined_tables()
        if CFG.LLM_UI_MARKDOWN_TABLE_LINES_ENABLED
        else nullcontext()
    )
    with table_lines:
        with console.capture() as capture:
            console.print(markdown)

    output = capture.get()
    # Strip RGB background colors (e.g., 48;2;39;40;34) to ensure transparency
    # Matches ;48;2;... or [48;2;...
    output = re.sub(r"(?:(?<=\[)|;)48;2;\d+;\d+;\d+", "", output)

    return strip_trailing_padding(output)
