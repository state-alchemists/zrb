"""Stripping ANSI escapes from terminal output, whole or read in chunks.

`strip_ansi` keeps only tabs and newlines, since a carriage return or a
device-control string can move the cursor over what is already on screen;
`IncrementalAnsiStripper` holds back a sequence a read boundary cut in half.
Emitting styling at all is `style`'s.
"""

import re

_TRAILING_BLANK = re.compile(r"((?:\s|\x1b\[[0-9;]*m)+)$")
_WHITESPACE = re.compile(r"\s+")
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


def _is_cut_short(tail: str) -> bool:
    """True when *tail*, starting at an `ESC`, ends before its sequence does."""
    return _COMPLETE_ESCAPE.match(tail) is None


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
