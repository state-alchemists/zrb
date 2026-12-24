"""Rendering markdown to a terminal string, with math, diagrams and ruled tables.

Rich does the layout; this adds what it does not offer — converted math and
diagrams when config enables them, and a rule between table rows by swapping
the class rich's markdown renderer names. Shaping a markdown document is
`zrb.util.markdown`'s.
"""

from __future__ import annotations

import re
import threading
from collections.abc import Generator
from contextlib import contextmanager, nullcontext
from typing import TYPE_CHECKING

from zrb.util.cli.ansi import strip_trailing_padding
from zrb.util.cli.latex_math import convert_math_to_unicode
from zrb.util.cli.mermaid_diagram import convert_mermaid_to_art

if TYPE_CHECKING:
    from rich.console import Console, ConsoleOptions, RenderResult
    from rich.theme import Theme

    from zrb.config.config import Config

# The swap below is one value on the `rich.markdown` module, so a render
# entering while another is inside it would see the other's class.
_TABLE_SWAP_LOCK = threading.RLock()


def render_markdown(
    markdown_text: str, width: int | None = None, theme: "Theme | None" = None
) -> str:
    """
    Renders Markdown to a string, ensuring link URLs are visible.
    """
    # lazy: heavy third-party
    from rich.console import Console
    from rich.markdown import Markdown

    from zrb.config.config import (
        CFG,  # lazy: zrb internal (heavy via transitive — CFG composes 15 mixins)
    )

    if CFG.LLM_UI_MARKDOWN_MATH_ENABLED:
        markdown_text = convert_math_to_unicode(markdown_text)
    if CFG.LLM_UI_MARKDOWN_MERMAID_ENABLED:
        markdown_text = convert_mermaid_to_art(markdown_text, width=width)
    console = Console(
        width=width,
        theme=theme if theme is not None else _create_default_theme(CFG),
        force_terminal=True,
    )
    markdown = Markdown(markdown_text, hyperlinks=False)
    table_lines = (
        _row_lined_tables()
        if CFG.LLM_UI_MARKDOWN_TABLE_LINES_ENABLED
        else nullcontext()
    )
    with table_lines:
        with console.capture() as capture:
            console.print(markdown)
    # Strip RGB background colors (`;48;2;...` or `[48;2;...`) so the terminal
    # background shows through.
    output = re.sub(r"(?:(?<=\[)|;)48;2;\d+;\d+;\d+", "", capture.get())
    return strip_trailing_padding(output)


def _create_default_theme(cfg: "Config") -> "Theme":
    # lazy: heavy third-party
    from rich.theme import Theme

    return Theme(
        {
            "markdown.link": cfg.LLM_UI_STYLE_MARKDOWN_LINK,
            "markdown.link_url": cfg.LLM_UI_STYLE_MARKDOWN_LINK_URL,
            "markdown.h1": cfg.LLM_UI_STYLE_MARKDOWN_H1,
            "markdown.code": cfg.LLM_UI_STYLE_MARKDOWN_CODE,
        }
    )


@contextmanager
def _row_lined_tables() -> Generator[None]:
    """Give every markdown table a rule between its rows.

    Rich's `Markdown` builds a table with `box.SIMPLE` — a header rule and
    nothing between the rows — and offers no way to ask for more, so the class
    it names in `rich.markdown` is swapped for the block and put back after it.
    The box is `SIMPLE` with its row rule filled in: the same shape, still no
    outer edges. The lock is held for the block as well, so a second render
    cannot enter while this swap is in place and leave its table on the wrong
    class, and whatever stood there before is put back exactly as it was found.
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

    with _TABLE_SWAP_LOCK:
        previous_table = getattr(rich_markdown, "Table", Table)
        setattr(rich_markdown, "Table", _RowLinedTable)
        try:
            yield
        finally:
            setattr(rich_markdown, "Table", previous_table)
