"""Diffs for a tool call's argument block, and their markdown rendering.

Each line carries its number beside the marker, trailing spaces and tabs are marked so a
whitespace-only change cannot read as no change, and long lines wrap to the terminal
width. Which tool call gets a diff is the formatters' decision, not this module's.
"""

import difflib
import re
import textwrap

from zrb.util.cli.markdown import render_markdown
from zrb.util.cli.terminal import get_terminal_size

# Trailing whitespace and tabs are invisible, so a diff line whose only change
# is one of them renders exactly like its counterpart: removing three trailing
# spaces reads as deleting a line and adding it back.
_WHITESPACE_MARKS = {" ": "·", "\t": "→"}


def _mark_invisible_whitespace(line: str) -> str:
    """`·` for each trailing space, `→` for each tab, the rest untouched."""
    body = line.rstrip(" \t")
    if body == line and "\t" not in line:
        return line
    marks = _WHITESPACE_MARKS
    marked_body = "".join(marks.get(char, char) for char in body)
    marked_tail = "".join(marks.get(char, char) for char in line[len(body) :])
    return marked_body + marked_tail


def format_diff(
    old_content: str,
    new_content: str,
    path: str,
    term_width: int | None = None,
) -> str:
    """Markdown-formatted diff with line numbers: `[Marker] [LineNo] [Content]`.

    Preserves diff syntax highlighting (red/green) while showing line
    numbers. Long lines wrap to fit `term_width` (the terminal width, when
    known).
    """
    diff_lines = list(
        difflib.unified_diff(
            old_content.splitlines(keepends=True),
            new_content.splitlines(keepends=True),
            fromfile=path,
            tofile=path,
        )
    )

    if not diff_lines:
        return ""

    formatted_lines = []

    old_lineno = 0
    new_lineno = 0

    hunk_re = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")

    ln_width = 4
    # Marker (1) + Space (1) + LineNo (4) + Space (2)
    prefix_len = 1 + 1 + ln_width + 2

    if term_width is not None:
        calculated_width = term_width - prefix_len - 10
    else:
        try:
            # Not shutil.get_terminal_size(): the TUI redirects stdout/stderr
            # fds to a capture pipe, so that only sees a pipe and falls back to
            # 80. This helper falls through to stdin (fd 0, not redirected) and
            # recovers the real width.
            term_width = get_terminal_size().columns
            calculated_width = term_width - prefix_len - 10
        except Exception:
            calculated_width = 80 - prefix_len - 10

    min_content_width = 40
    content_width = max(min_content_width, calculated_width)

    for line in diff_lines:
        if line.startswith("---") or line.startswith("+++"):
            formatted_lines.append(line.rstrip("\n"))
            continue

        if line.startswith("@@"):
            match = hunk_re.match(line)
            if match:
                old_start = int(match.group(1))
                new_start = int(match.group(3))
                old_lineno = old_start - 1
                new_lineno = new_start - 1
                formatted_lines.append(f"@@ -{old_start} +{new_start} @@")
            continue

        raw_line = _mark_invisible_whitespace(line[1:].rstrip("\n"))

        marker = ""
        lineno_str = ""

        if line.startswith(" "):  # Context
            old_lineno += 1
            new_lineno += 1
            marker = " "
            lineno_str = str(new_lineno)

        elif line.startswith("-"):  # Delete
            old_lineno += 1
            marker = "-"
            lineno_str = str(old_lineno)

        elif line.startswith("+"):  # Insert
            new_lineno += 1
            marker = "+"
            lineno_str = str(new_lineno)

        lineno_field = lineno_str.rjust(ln_width)
        prefix = f"{marker} {lineno_field}  "

        # Continuation lines keep the marker so the highlighter colors them.
        continuation_prefix = marker + " " * (len(prefix) - 1)

        wrapped_lines = textwrap.wrap(
            raw_line,
            width=content_width,
            replace_whitespace=False,
            drop_whitespace=False,
        )

        if not wrapped_lines:
            formatted_lines.append(prefix.rstrip())
        else:
            formatted_lines.append(f"{prefix}{wrapped_lines[0]}")
            for wrapped_line in wrapped_lines[1:]:
                formatted_lines.append(f"{continuation_prefix}{wrapped_line}")

    return "```diff\n" + "\n".join(formatted_lines) + "\n```"


def render_indented_markdown(markdown: str) -> str:
    """Render *markdown* at the real terminal width, indented under a tool line.

    ``width=None`` would make Rich fall back to 80 when stdout is a capture
    pipe, re-wrapping the already-wide lines `format_diff` produced.
    """
    rendered = render_markdown(markdown, width=get_terminal_size().columns)
    return "\n".join(" " * 7 + line for line in rendered.splitlines())
