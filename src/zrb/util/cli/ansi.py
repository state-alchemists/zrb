import re

_TRAILING_BLANK = re.compile(r"((?:\s|\x1b\[[0-9;]*m)+)$")
_WHITESPACE = re.compile(r"\s+")
_ANSI_ESCAPE = re.compile(
    r"(?:\x1B\[[0-?]*[ -/]*[@-~])|"  # CSI (Control Sequence Introducer)
    r"(?:\x1B\][^\a\x1b]*[\a\x1b])|"  # OSC (Operating System Command)
    r"(?:\x1B[0-9=>])"  # Simple 2-byte (DECSC, DECRC, etc.)
)


def strip_ansi(text: str) -> str:
    """Remove ANSI escape sequences (color/style codes, OSC, ...) from `text`."""
    return _ANSI_ESCAPE.sub("", text)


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


#: Longest a stripped escape sequence gets. A longer tail that starts with
#: `\x1b` is text, not a sequence a chunk boundary cut in half, so holding it
#: back would only delay output.
_MAX_ESCAPE_LENGTH = 64


class IncrementalAnsiStripper:
    """Strip ANSI escapes from a stream of text split wherever it was read.

    `strip_ansi` per chunk leaves a sequence a boundary cut in half: neither
    half matches, so both survive. This holds such a tail back until the rest
    of it arrives, and `flush` releases one that never completed.
    """

    def __init__(self) -> None:
        self._pending = ""

    def feed(self, text: str) -> str:
        """Return *text* stripped, holding back an escape sequence cut in half."""
        text = self._pending + text
        cut = text.rfind("\x1b")
        if cut != -1:
            tail = text[cut:]
            if len(tail) <= _MAX_ESCAPE_LENGTH and strip_ansi(tail) == tail:
                self._pending = tail
                text = text[:cut]
            else:
                self._pending = ""
        return strip_ansi(text)

    def flush(self) -> str:
        """Release the held tail, stripped as it stands; call at end of stream."""
        pending, self._pending = self._pending, ""
        return strip_ansi(pending)
