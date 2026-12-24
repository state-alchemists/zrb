"""Matching a regex against one file for `Grep`: the bounded read, the match, its context.

Directories, devices, binary files and oversized files are skipped unread; a line too
long for the regex engine to run on whole is matched a window at a time. Walking a tree
and shaping the result is `search`'s job.
"""

import functools
import io
import os
import re
import stat
from dataclasses import dataclass
from typing import TypedDict

from zrb.config.config import CFG
from zrb.util.truncate import truncate_text

_MAX_LINE_LENGTH = 1000
# A file larger than this is skipped (Read caps a file at the same size).
MAX_SEARCH_FILE_BYTES = 10 * 1024 * 1024
# Leading bytes inspected for a NUL, which marks a binary file; a NUL further in
# is found when the file is read.
_BINARY_SNIFF_BYTES = 8192
# A longer line is matched a window at a time: Python's backtracking regex
# engine has no timeout, so one minified line matched whole could dominate the
# run, while a head-only match would hide whatever follows it. Windows overlap
# so a match that straddles two is still seen.
MAX_REGEX_LINE_LENGTH = 16 * 1024
REGEX_WINDOW_OVERLAP = MAX_REGEX_LINE_LENGTH // 2
# Head-keep cap on the number of matches reported for one file.
MAX_MATCHES_PER_FILE = 100

# What cannot be an anchor: an escape (but `\A`), or a character class (`[^x]`).
_NOT_AN_ANCHOR = re.compile(r"\\[^A]|\[\^?(?:\\.|[^\]\\])*\]")


class FileMatch(TypedDict):
    """One regex match, with the context lines around it.

    The per-file truncation marker is a match too, with ``line_number`` 0.
    """

    line_number: int
    line_content: str
    context_before: list[str]
    context_after: list[str]


@dataclass
class FileScanNotes:
    """What a file's scan found out about the file beyond its matches."""

    windowed: bool = False
    binary: bool = False
    grew: bool = False


def get_file_matches(
    file_path: str,
    pattern: re.Pattern,
    context_lines: int = 2,
    prechecked: bool = False,
    notes: "FileScanNotes | None" = None,
) -> list[FileMatch]:
    """Search for regex matches in a file with context.

    Directories, devices, binary files and files over `MAX_SEARCH_FILE_BYTES`
    have no matches to report and are skipped unread. Reading stops at the
    first match past `MAX_MATCHES_PER_FILE`. A caller that has already asked
    `is_searchable_file` passes ``prechecked`` so the file is not sniffed twice.
    A caller that passes ``notes`` is told when a line was longer than
    `MAX_REGEX_LINE_LENGTH` and so searched a window at a time, and when a NUL
    byte showed the file to be binary beyond the head the sniff looked at, or when
    the file turned out to be over `MAX_SEARCH_FILE_BYTES` after all; such a file
    yields no matches.
    """
    if not prechecked and not is_searchable_file(file_path):
        return []
    notes = FileScanNotes() if notes is None else notes

    lines = _read_lines_within_limit(file_path)
    if lines is None:
        notes.grew = True
        return []
    if any("\0" in line for line in lines):
        notes.binary = True
        return []
    matches: list[FileMatch] = []
    for line_idx, line in enumerate(lines):
        if len(line) > MAX_REGEX_LINE_LENGTH:
            notes.windowed = True
        if not _has_match_in_line(pattern, line):
            continue
        if len(matches) >= MAX_MATCHES_PER_FILE:
            matches.append(_truncation_marker())
            break
        matches.append(_build_file_match(lines, line_idx, context_lines))
    return matches


def is_searchable_file(file_path: str) -> bool:
    """Whether *file_path* is a regular, text-looking file small enough to scan."""
    file_stat = os.stat(file_path)
    if not stat.S_ISREG(file_stat.st_mode):
        return False
    if file_stat.st_size > MAX_SEARCH_FILE_BYTES:
        CFG.LOGGER.debug(
            f"file_search: skipped oversized file {file_path} "
            f"({file_stat.st_size} bytes)"
        )
        return False
    with open(file_path, "rb") as f:
        return b"\0" not in f.read(_BINARY_SNIFF_BYTES)


def _read_lines_within_limit(file_path: str) -> list[str] | None:
    """The lines of *file_path*, or None if it is over `MAX_SEARCH_FILE_BYTES`.

    Reads bytes, one past the limit, so a file that grew after it was measured is
    noticed here instead of being read to its end; the lines are what
    `open(..., "r")` would give (universal newlines).
    """
    with open(file_path, "rb") as f:
        raw = f.read(MAX_SEARCH_FILE_BYTES + 1)
    if len(raw) > MAX_SEARCH_FILE_BYTES:
        return None
    with io.TextIOWrapper(io.BytesIO(raw), encoding="utf-8", errors="ignore") as text:
        return text.readlines()


def _has_match_in_line(pattern: re.Pattern, line: str) -> bool:
    """Whether *pattern* matches somewhere in *line*, at bounded cost per search.

    A line within `MAX_REGEX_LINE_LENGTH` is searched whole, and so is one the
    pattern anchors to its start: such a match begins at the first character
    and may run as far as the pattern lets it, which no window can see, and
    one anchored attempt costs no more than one window.

    Any other long line is searched in windows that overlap by
    `REGEX_WINDOW_OVERLAP`, so the regex never runs on more than one window and
    a match up to that long is found wherever it sits. A longer match that
    straddles two windows is the one case this can miss, which is the price of a
    regex engine that cannot be interrupted; the result says when a line was
    searched this way. `pos` and `endpos` keep lookbehind honest; a match that
    ends exactly at a window's edge may be the edge's doing (`$`, `\\b`), so it
    is confirmed against the text just beyond.
    """
    if len(line) <= MAX_REGEX_LINE_LENGTH or _is_start_anchored(pattern):
        return pattern.search(line) is not None
    for start in range(0, len(line), MAX_REGEX_LINE_LENGTH):
        end = min(len(line), start + MAX_REGEX_LINE_LENGTH + REGEX_WINDOW_OVERLAP)
        found = pattern.search(line, start, end)
        if found is None:
            continue
        if found.end() < end or end == len(line):
            return True
        beyond = min(len(line), end + REGEX_WINDOW_OVERLAP)
        if pattern.search(line, found.start(), beyond) is not None:
            return True
    return False


@functools.lru_cache(maxsize=64)
def _is_start_anchored(pattern: re.Pattern) -> bool:
    """Whether *pattern* mentions `^` or `\\A` outside a class or an escape.

    Conservative: a pattern this calls anchored is merely searched whole.
    """
    bare = _NOT_AN_ANCHOR.sub("", pattern.pattern)
    return "^" in bare or "\\A" in bare


def _build_file_match(lines: list[str], line_idx: int, context_lines: int) -> FileMatch:
    context_start = max(0, line_idx - context_lines)
    context_end = min(len(lines), line_idx + context_lines + 1)
    return {
        "line_number": line_idx + 1,
        "line_content": _truncate_match_line(lines[line_idx]),
        "context_before": [
            _truncate_match_line(lines[j]) for j in range(context_start, line_idx)
        ],
        "context_after": [
            _truncate_match_line(lines[j]) for j in range(line_idx + 1, context_end)
        ],
    }


def _truncate_match_line(text: str) -> str:
    out, _ = truncate_text(text.rstrip(), _MAX_LINE_LENGTH, keep="head")
    return out


def _truncation_marker() -> FileMatch:
    return {
        "line_number": 0,
        "line_content": (
            "[TRUNCATED further matches in this file. Showing first "
            f"{MAX_MATCHES_PER_FILE}.]"
        ),
        "context_before": [],
        "context_after": [],
    }
