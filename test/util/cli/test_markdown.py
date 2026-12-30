"""Tests for render_markdown's CFG-driven theme."""

import pytest

from zrb.util.cli.markdown import render_markdown


@pytest.fixture(autouse=True)
def _color_terminal(monkeypatch):
    """Ensure Rich emits ANSI styles even when tests run under TERM=dumb or NO_COLOR."""
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.delenv("NO_COLOR", raising=False)


class TestRenderMarkdown:
    def test_renders_content(self):
        out = render_markdown("# Title\n\nbody `code` [x](http://e)")
        assert "Title" in out
        assert "body" in out

    def test_cfg_markdown_style_affects_output(self, monkeypatch):
        # Same source rendered with two different code styles must differ,
        # proving the CFG knob (not a hardcoded theme) drives the output.
        md = "inline `snippet` here"
        monkeypatch.setenv("ZRB_LLM_UI_STYLE_MARKDOWN_CODE", "bold red")
        red = render_markdown(md)
        monkeypatch.setenv("ZRB_LLM_UI_STYLE_MARKDOWN_CODE", "bold green")
        green = render_markdown(md)
        assert red != green

    def test_explicit_theme_bypasses_cfg(self, monkeypatch):
        # Passing a theme object short-circuits the CFG path.
        from rich.theme import Theme

        monkeypatch.setenv("ZRB_LLM_UI_STYLE_MARKDOWN_CODE", "bold red")
        explicit = render_markdown("`x`", theme=Theme({"markdown.code": "bold green"}))
        cfg_driven = render_markdown("`x`")
        assert explicit != cfg_driven

    def test_math_conversion_toggle(self, monkeypatch):
        monkeypatch.setenv("ZRB_LLM_UI_MARKDOWN_MATH_ENABLED", "off")
        off = render_markdown(r"$\alpha$")
        assert r"$\alpha$" in off

        monkeypatch.setenv("ZRB_LLM_UI_MARKDOWN_MATH_ENABLED", "on")
        on = render_markdown(r"$\alpha$")
        assert "α" in on

    def test_math_conversion_ignores_fenced_code(self):
        # A `$` inside a fenced code block (e.g. a diff/tool-call preview)
        # must survive untouched all the way through to the rendered output.
        out = render_markdown("```bash\necho $HOME\n```")
        assert "$HOME" in out

    def test_mermaid_conversion_toggle(self, monkeypatch):
        md = "```mermaid\ngraph TD\n    A --> B\n```"

        monkeypatch.setenv("ZRB_LLM_UI_MARKDOWN_MERMAID_ENABLED", "off")
        off = render_markdown(md)
        assert "graph TD" in off

        monkeypatch.setenv("ZRB_LLM_UI_MARKDOWN_MERMAID_ENABLED", "on")
        on = render_markdown(md)
        assert "graph TD" not in on
        assert "A" in on and "B" in on

    def test_mermaid_conversion_ignores_non_mermaid_fence(self):
        out = render_markdown("```bash\necho $HOME\n```")
        assert "$HOME" in out

    def test_mermaid_diagram_survives_a_narrower_width(self):
        # Simulates a terminal resize: `rewrap_output` re-renders the same
        # source at the new (narrower) width. Before the diagram shrank to
        # fit, Rich word-wrapped wide box-drawing lines mid-character at a
        # narrow width, splitting them into extra, misaligned lines. Each
        # line the shrink-to-fit step produces must survive as one
        # contiguous, unbroken line in the final rendered output.
        import re as _re

        from zrb.util.cli.mermaid_diagram import convert_mermaid_to_art

        md = (
            "```mermaid\ngraph TD\n"
            "    A[Node One] --> B{Check}\n"
            "    B -->|Yes| C[Continue]\n"
            "    B -->|No| D[Abort]\n```"
        )
        narrow_width = 30

        shrunk = convert_mermaid_to_art(md, width=narrow_width)
        diagram_lines = [
            line
            for line in shrunk.split("```\n", 1)[1].rsplit("\n```", 1)[0].splitlines()
            if line.strip()
        ]

        out = render_markdown(md, width=narrow_width)
        plain = _re.sub(r"\x1b\[[0-9;]*m", "", out)
        for line in diagram_lines:
            assert line in plain

    def test_table_row_lines_toggle(self, monkeypatch):
        # A rule separates the table's rows when the knob is on, and the class
        # swap that draws it is put back, so the render with the knob off that
        # follows is unchanged.
        import re as _re

        md = "| a | b |\n|---|---|\n| 1 | 2 |\n| 3 | 4 |\n"

        def rule_lines(rendered: str) -> int:
            plain = _re.sub(r"\x1b\[[0-9;]*m", "", rendered)
            return sum(
                1
                for line in plain.splitlines()
                if line.strip() and set(line.strip()) == {"─"}
            )

        monkeypatch.setenv("ZRB_LLM_UI_MARKDOWN_TABLE_LINES_ENABLED", "off")
        before = rule_lines(render_markdown(md, width=40))
        monkeypatch.setenv("ZRB_LLM_UI_MARKDOWN_TABLE_LINES_ENABLED", "on")
        during = rule_lines(render_markdown(md, width=40))
        monkeypatch.setenv("ZRB_LLM_UI_MARKDOWN_TABLE_LINES_ENABLED", "off")
        after = rule_lines(render_markdown(md, width=40))

        assert during == before + 1
        assert after == before

    def test_table_row_lines_keep_every_cell(self):
        out = render_markdown("| a | b |\n|---|---|\n| 1 | 2 |\n", width=40)
        assert "a" in out and "b" in out
        assert "1" in out and "2" in out

    def test_table_row_lines_sit_between_the_rows(self):
        # Position, not just count: a rule one slot off would still be a rule.
        import re as _re

        md = "| a | b |\n|---|---|\n| 1 | 2 |\n| 3 | 4 |\n"
        plain = _re.sub(r"\x1b\[[0-9;]*m", "", render_markdown(md, width=40))
        content = [line.strip() for line in plain.splitlines() if line.strip()]

        assert content[0] == "a  b"
        assert set(content[1]) == {"─"}
        assert content[2] == "1  2"
        assert set(content[3]) == {"─"}
        assert content[4] == "3  4"
        assert len(content) == 5

    def test_table_row_lines_follow_a_wrapped_row(self):
        # The motivating case: a row whose text wraps must stay one row, so the
        # rule goes after its last line, not through the middle of it.
        import re as _re

        md = (
            "| name | note |\n|---|---|\n"
            "| alpha | a note long enough to wrap |\n"
            "| beta | short |\n"
        )
        plain = _re.sub(r"\x1b\[[0-9;]*m", "", render_markdown(md, width=30))
        content = [line.strip() for line in plain.splitlines() if line.strip()]
        rules = [i for i, line in enumerate(content) if set(line) == {"─"}]

        assert len(rules) == 2
        assert rules[1] - rules[0] > 2  # the first row took more than one line
        assert content[rules[1] + 1].startswith("beta")

    def test_the_swap_puts_back_the_class_it_found(self):
        # Something else may have put its own table class on the module; the
        # render must leave that one in place, not rich's.
        import rich.markdown as rich_markdown
        from rich.table import Table as RichTable

        class CustomTable(RichTable):
            pass

        original = getattr(rich_markdown, "Table")
        setattr(rich_markdown, "Table", CustomTable)
        try:
            render_markdown("| a | b |\n|---|---|\n| 1 | 2 |\n", width=40)
            assert getattr(rich_markdown, "Table") is CustomTable
        finally:
            setattr(rich_markdown, "Table", original)
