"""Finding Markdown code fences in one linear pass.

`latex_math` and `mermaid_diagram` each rewrite some fences and leave the rest
alone. A regex that pairs an opening fence with a closing one backtracks to the
end of the text for every opener that never closes, so a long run of unclosed
fences costs quadratic time; this scan reads each line once. As in CommonMark,
a fence that never closes runs to the end of the text and is left as written.
"""

from collections.abc import Callable

_FENCE_CHARS = "`~"
_MIN_FENCE_LENGTH = 3


def replace_fenced_blocks(
    text: str, rewrite: Callable[[str, str, str, str], str]
) -> str:
    """*text* with every closed fenced block replaced by what *rewrite* returns.

    A fence opens on a line that starts, at column 0, with a run of three or
    more backticks or tildes. A later line that starts with that same run, and
    carries nothing but more fence characters and blanks after it, closes it.
    *rewrite* is called with ``(raw, fence, info, body)``: the whole block
    without its final newline, the opening run, the rest of the opening line,
    and the lines between the two fences, each ending in a newline.
    """
    lines = text.split("\n")
    last = len(lines) - 1
    out: list[str] = []
    index = 0
    while index <= last:
        line = lines[index]
        fence = _opening_fence(line) if index < last else None
        if fence is None:
            out.append(line)
            index += 1
            continue
        close = _find_closing_line(lines, index + 1, fence)
        if close is None:
            out.extend(lines[index:])
            break
        body = "".join(f"{body_line}\n" for body_line in lines[index + 1 : close])
        raw = "\n".join(lines[index : close + 1])
        out.append(rewrite(raw, fence, line[len(fence) :], body))
        index = close + 1
    return "\n".join(out)


def _opening_fence(line: str) -> str | None:
    if not line or line[0] not in _FENCE_CHARS:
        return None
    length = len(line) - len(line.lstrip(line[0]))
    return line[:length] if length >= _MIN_FENCE_LENGTH else None


def _find_closing_line(lines: list[str], start: int, fence: str) -> int | None:
    for index in range(start, len(lines)):
        line = lines[index]
        # A closing fence is the opener's own character, at least as long, then
        # only spaces: a line that mixes backticks and tildes closes nothing.
        if line.startswith(fence) and not line[len(fence) :].rstrip(" \t").strip(
            fence[0]
        ):
            return index
    return None
