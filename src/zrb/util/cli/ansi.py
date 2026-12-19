"""Stripping ANSI escapes from terminal output, whole or read in chunks.

`strip_ansi` keeps only tabs and newlines, since a carriage return or a
device-control string can move the cursor over what is already on screen;
`IncrementalAnsiStripper` holds back a sequence a read boundary cut in half.
Emitting styling at all is `style`'s.
"""

import re

# The escape families that alter the screen or the glyphs, plus a lone ESC. A
# string sequence ends at ST or BEL, and one that never ends stops at the
# newline instead of swallowing the text after it.
_ANSI_ESCAPE = re.compile(
    r"(?:\x1B\[[0-?]*[ -/]*[@-~])|"  # CSI (Control Sequence Introducer)
    r"(?:\x1B(?:\]|[PX^_])[^\a\x1B\n]*(?:\x1B\\|\a|\x1B)?)|"  # OSC, DCS, SOS, PM, APC
    r"(?:\x1B[ -/]*[0-~])|"  # ESC, intermediates, final (charset, ESC c, ESC D, ...)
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


#: Longest a stripped escape sequence gets. A longer tail that starts with
#: `\x1b` is text, not a sequence a chunk boundary cut in half, so holding it
#: back would only delay output.
_MAX_ESCAPE_LENGTH = 64

#: An escape sequence as it begins, whole. A tail that matches none of these
#: ends inside a sequence, so a read boundary cut it. The judgement is made here
#: rather than by asking `strip_ansi` whether it changed anything: once a
#: stripper learns to eat a lone or a partial introducer, it answers "changed"
#: for a cut sequence too, and the half is printed as text — `31m` where a
#: colour code was split. The lookahead keeps an introducer from reading as an
#: ESC with a final byte, which is what `ESC [` alone would otherwise look like.
_COMPLETE_ESCAPE = re.compile(
    r"\x1B\[[0-?]*[ -/]*[@-~]"  # CSI, to its final byte
    r"|\x1B(?:\]|[PX^_])[^\a\x1B\n]*(?:\x1B\\|\a)"  # OSC, DCS, SOS, PM, APC
    r"|\x1B(?![\[\]PX^_])[ -/]*[0-~]"  # ESC, intermediates, final
)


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
            if len(tail) <= _MAX_ESCAPE_LENGTH and _is_cut_short(tail):
                self._pending = tail
                text = text[:cut]
            else:
                self._pending = ""
        return strip_ansi(text)

    def flush(self) -> str:
        """Release the held tail, stripped as it stands; call at end of stream."""
        pending, self._pending = self._pending, ""
        return strip_ansi(pending)


def _strip_line(line: str) -> str:
    """*line* without its trailing blanks, keeping any style codes among them.

    Scans from the right, one character at a time: a regex for "a run of blanks
    and style codes at the end" is retried from every blank and is quadratic on a
    long run of blanks.
    """
    end = len(line)
    kept_codes: list[str] = []
    while end > 0:
        if line[end - 1].isspace():
            end -= 1
            continue
        code_start = _style_code_start(line, end)
        if code_start is None:
            break
        kept_codes.append(line[code_start:end])
        end = code_start
    if end == len(line):
        return line
    return line[:end] + "".join(reversed(kept_codes))


def _style_code_start(line: str, end: int) -> int | None:
    """Where the `ESC [ params m` code that ends at *end* starts, or `None`."""
    if line[end - 1] != "m":
        return None
    start = end - 2
    while start >= 0 and ("0" <= line[start] <= "9" or line[start] == ";"):
        start -= 1
    if start >= 1 and line[start] == "[" and line[start - 1] == "\x1b":
        return start - 1
    return None


def _is_cut_short(tail: str) -> bool:
    """True when *tail*, starting at an `ESC`, ends before its sequence does."""
    return _COMPLETE_ESCAPE.match(tail) is None
