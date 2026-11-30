import re

_TRAILING_BLANK = re.compile(r"((?:\s|\x1b\[[0-9;]*m)+)$")
_WHITESPACE = re.compile(r"\s+")
# The escape families that alter the screen or the glyphs, plus a lone ESC. A
# string sequence ends at ST or BEL, and one that never ends stops at the
# newline instead of swallowing the text after it.
_ANSI_ESCAPE = re.compile(
    r"(?:\x1B\[[0-?]*[ -/]*[@-~])|"  # CSI (Control Sequence Introducer)
    r"(?:\x1B(?:\]|[PX^_])[^\a\x1B\n]*(?:\x1B\\|\a|\x1B)?)|"  # OSC, DCS, SOS, PM, APC
    r"(?:\x1B\\)|"  # A string terminator whose string was cut by a newline
    r"(?:\x1B[ -/][0-~])|"  # ESC, intermediate, final (charset selection, ...)
    r"(?:\x1B[0-9=>])|"  # Simple 2-byte (DECSC, DECRC, etc.)
    r"(?:\x1B)"  # A lone ESC, so no dangling introducer is left behind
)
# C0 controls other than TAB and LF, which text keeps.
_C0_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f]")


def strip_ansi(text: str) -> str:
    """Remove ANSI escape sequences and control characters from `text`.

    Terminal output carrying a carriage return, a backspace or a
    device-control string can move the cursor over lines already on screen, so
    only `\\n` and `\\t` survive.
    """
    return _C0_CONTROL.sub("", _ANSI_ESCAPE.sub("", text))


def strip_trailing_padding(text: str) -> str:
    """Drop each line's trailing spaces while keeping its trailing ANSI codes.

    Rich pads lines to the console width, and `rstrip()` misses the padding
    when the line ends with a reset sequence.
    """
    return "\n".join(_strip_line(line) for line in text.splitlines())


def _strip_line(line: str) -> str:
    match = _TRAILING_BLANK.search(line)
    if not match:
        return line
    tail = _WHITESPACE.sub("", match.group(1))
    return line[: match.start(1)] + tail
