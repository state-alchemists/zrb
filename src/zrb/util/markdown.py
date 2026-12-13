"""Shaping a markdown document: sections, header demotion, and the first heading.

Fenced code is tracked across lines, so a `#` inside an example is never read
as a heading — that is what makes demotion and the title search safe on
generated documents.
"""

import re


def _adjust_markdown_headers(md: str, level_change: int) -> str:
    lines = md.split("\n")
    new_lines = []
    # The open fence run (e.g. "```"), or "" outside a fenced block. One value,
    # not a stack: CommonMark does not nest fences — a fence run inside a block
    # is its content until a run of the same character, at least as long, with
    # nothing but whitespace after it closes the block.
    fence = ""
    for line in lines:
        fence_match = re.match(r"(`{3,}|~{3,})(.*)", line.strip())
        if fence_match:
            marker, rest = fence_match.groups()
            if not fence:
                fence = marker
                new_lines.append(line)
                continue
            if marker[0] == fence[0] and len(marker) >= len(fence) and not rest.strip():
                # A closing fence carries nothing but whitespace after it; a
                # fence run with an info string (` ```python `) is code inside
                # the block, so it must not close the block early.
                fence = ""
                new_lines.append(line)
                continue
            new_lines.append(line)
            continue
        if fence:
            new_lines.append(line)
            continue
        match = re.match(r"^(#{1,6})(\s)", line)
        if match:
            current_level = len(match.group(1))
            new_level = max(1, current_level + level_change)
            new_header = "#" * new_level + line[current_level:]
            new_lines.append(new_header)
        else:
            new_lines.append(line)
    return "\n".join(new_lines).rstrip()


def demote_markdown_headers(md: str) -> str:
    return _adjust_markdown_headers(md, level_change=1)


def create_markdown_section(header: str, content: str, as_code: bool = False) -> str:
    if content.strip() == "":
        return ""
    if as_code:
        # The fence should be one longer than the longest sequence found
        longest_backtick_sequence = 0
        for match in re.finditer(r"`+", content):
            longest_backtick_sequence = max(
                longest_backtick_sequence, len(match.group(0))
            )

        fence_len = 4
        if longest_backtick_sequence >= fence_len:
            fence_len = longest_backtick_sequence + 1
        fence = "`" * fence_len
        return f"# {header}\n{fence}\n{content.strip()}\n{fence}\n"
    return f"# {header}\n{demote_markdown_headers(content.strip())}\n"


def get_first_heading(content: str) -> str | None:
    """The text of the first `# ` heading, or `None` when there is none.

    Follows CommonMark: a heading is indented at most three spaces (four, or a
    tab, makes an indented code block), and lines inside a fenced code block
    are code, so a `# comment` in an example never becomes the title.
    """
    fence: str | None = None
    for line in content.splitlines():
        indent = len(line) - len(line.lstrip(" "))
        body = line[indent:]
        fence_match = re.match(r"(`{3,}|~{3,})(.*)", body) if indent < 4 else None
        if fence_match:
            marker, rest = fence_match.groups()
            if fence is None:
                # A backtick fence's info string may not contain a backtick.
                if not (marker[0] == "`" and "`" in rest):
                    fence = marker
                    continue
            elif (
                marker[0] == fence[0] and len(marker) >= len(fence) and not rest.strip()
            ):
                # A closing fence carries nothing but whitespace after it.
                fence = None
                continue
        if fence is None and indent < 4 and body.startswith("# "):
            return body[2:].strip()
    return None
