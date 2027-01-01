"""`Edit`: replaces text in a file that already exists, and checks the result.

A match found only after whitespace is normalized says so, and a result that will
not parse is refused before anything is written. The file keeps the line endings it
already had. Rewriting a whole file belongs to `Write`; the per-path lock comes from
`observation` and the diagnostics afterwards from `post_write_check`.
"""

import ast
import os
import re
from typing import Annotated

from pydantic import Field

from zrb.llm.capabilities.permission import Capability, tag
from zrb.llm.capabilities.tool.file.observation import (
    check_loadable_file,
    path_write_lock,
    record_observed,
)
from zrb.llm.capabilities.tool.file.post_write_check import (
    compose_write_result,
    format_post_write_diagnostics,
)
from zrb.llm.capabilities.tool.purpose import Purpose, requires_purpose
from zrb.llm.contracts.shared.ambient_state import resolve_worktree_path
from zrb.util.string.fuzzy_match import find_fuzzy_match
from zrb.util.truncate import truncate_display

_READ_LINE_NUMBER = re.compile(r"^ *\d+\t")

# Every way a text file can end a line, longest first so `\r\n` is not read as
# two breaks. Gives a replacement the ending the edited region uses.
_LINE_BREAK = re.compile(r"\r\n|\r|\n")


@requires_purpose
async def replace_in_file(
    path: Annotated[str, Field(description="File to edit.")],
    old_text: Annotated[
        str, Field(description="Exact text to replace, copied from Read.")
    ],
    new_text: Annotated[str, Field(description="Replacement text.")],
    count: Annotated[
        int,
        Field(
            description=(
                "Occurrences to replace; -1 replaces EVERY one. A count below "
                "the number of matches is refused, so pass 1 for one place."
            )
        ),
    ] = -1,
    purpose: Purpose = "",
) -> str:
    """Replaces text in an existing file. Read the file first and copy ``old_text``
    exactly, without Read's line-number prefix (the number and tab).

    Read the result, not only its status: it says how many places changed, and
    whether ``old_text`` only matched after ignoring whitespace (that match can
    land on a block at another indentation). If either surprises you, Read the
    file before anything else. Pass ``count=1`` unless you want every match
    replaced. A count smaller than the number of matches is refused and nothing
    is written, because it would change only the first ones whether or not they
    are the ones you meant: add a nearby line to ``old_text`` until it matches
    one place.

    An edit that would leave the file unparsable is refused and nothing is
    written. If the result starts with `FAILED` and lists `[DIAGNOSTIC]` errors,
    the edit was saved: do not repeat it — Read the file and fix those errors. A
    `[NOTE]` is advice; check it if it matters.
    """
    if old_text == "":
        # str.replace("", x) would insert x between every character.
        return (
            f"Error: old_text is empty for {path}. "
            "[SYSTEM SUGGESTION]: old_text must be a non-empty snippet copied "
            "verbatim from the file. To create or fully overwrite a file, use "
            "Write instead."
        )
    abs_path = resolve_worktree_path(path)
    async with path_write_lock(abs_path):
        return await _replace_in_file_locked(path, abs_path, old_text, new_text, count)


async def _replace_in_file_locked(
    path: str,
    abs_path: str,
    old_text: str,
    new_text: str,
    count: int,
) -> str:
    refusal = _describe_missing_file(path, abs_path) or check_loadable_file(abs_path)
    if refusal is not None:
        return refusal
    try:
        content = _read_text_keeping_line_breaks(abs_path)
    except Exception as e:
        return _describe_io_failure("read", path, e)

    actual_old, old_text, new_text, fuzzy_note = _locate_match(
        content, old_text, new_text
    )
    if actual_old is None:
        return _describe_missing_match(content, old_text, path)

    match_count = content.count(actual_old)
    if 0 < count < match_count:
        return _describe_ambiguous_match(path, content, actual_old, count)

    new_text, newline_note = _keep_line_break(actual_old, new_text)
    new_content = content.replace(actual_old, new_text, count)
    if _is_noop(content, new_content, actual_old, new_text):
        return _describe_noop(path, old_text, new_text, count)
    refused = _describe_unparsable_result(path, abs_path, content, new_content)
    if refused is not None:
        return refused

    try:
        _write_text_keeping_line_breaks(abs_path, new_content)
    except Exception as e:
        return _describe_io_failure("write", path, e)
    record_observed(abs_path, _as_universal_newlines(new_content))

    replacements = match_count if count < 0 else min(match_count, count)
    return compose_write_result(
        f"Successfully updated {path} ({replacements} replacement(s))"
        f"{fuzzy_note}{newline_note}",
        await format_post_write_diagnostics(abs_path, content),
    )


def _describe_missing_file(path: str, abs_path: str) -> str | None:
    """Explain an unreadable path, or return None when the file exists."""
    if os.path.exists(abs_path):
        return None
    parent = os.path.dirname(abs_path)
    if parent and not os.path.isdir(parent):
        # A missing directory means a wrong base path; suggesting Write would
        # create a new tree where nothing reads it.
        return (
            f"Error: File not found: {path} — its directory does not exist "
            f"either ({parent}). "
            "[SYSTEM SUGGESTION]: This is a wrong path, not a missing file. "
            "Re-resolve it against the working directory in System Context. "
            "Do not Write to it: that would create the directory and leave "
            "the file where nothing reads it."
        )
    return (
        f"Error: File not found: {path}. "
        "[SYSTEM SUGGESTION]: Check the path, or use Write to create the "
        "file if it should not exist yet."
    )


def _read_text_keeping_line_breaks(abs_path: str) -> str:
    """The file's text with its own line endings.

    `newline=""` skips universal-newline translation, which would turn a CRLF file
    into one text of `\\n` and make a one-line edit rewrite every line's bytes.
    """
    with open(abs_path, "r", encoding="utf-8", newline="") as f:
        return f.read()


def _write_text_keeping_line_breaks(abs_path: str, text: str) -> None:
    """Write *text* as it stands; the default translation would rewrite its `\\r\\n`."""
    with open(abs_path, "w", encoding="utf-8", newline="") as f:
        f.write(text)


def _describe_io_failure(action: str, path: str, error: Exception) -> str:
    return (
        f"Error: Cannot {action} file {path}: {error}. "
        f"[SYSTEM SUGGESTION]: Verify the path and your {action} permissions, "
        "then retry."
    )


def _locate_match(
    content: str, old_text: str, new_text: str
) -> tuple[str | None, str, str, str]:
    """Locate `old_text`: exact, then fuzzy, then with Read's line prefix stripped.

    Returns `(actual_old, old_text, new_text, note)`; `actual_old` is None when
    nothing matched. The prefix-strip strategy rewrites `old_text`/`new_text`.
    """
    if old_text in content:
        return old_text, old_text, new_text, ""

    matched = find_fuzzy_match(content, old_text)
    if matched is not None:
        return (
            matched,
            old_text,
            new_text,
            " — fuzzy match: old_text matched only after whitespace was "
            "normalized, so new_text was written with the indentation you "
            "supplied, not the file's. Read the edited region and confirm the "
            "indentation is correct before moving on.",
        )

    stripped_old = _strip_read_line_numbers(old_text)
    if stripped_old is not None:
        matched = (
            stripped_old
            if stripped_old in content
            else find_fuzzy_match(content, stripped_old)
        )
        if matched is not None:
            return (
                matched,
                stripped_old,
                _strip_prefix_per_line(new_text),
                " (stripped Read's line-number prefix from old_text)",
            )

    return None, old_text, new_text, ""


def _strip_read_line_numbers(text: str) -> str | None:
    """Undo ``Read``'s ``cat -n`` prefix, or ``None`` unless every line carries it."""
    lines = text.splitlines(keepends=True)
    if not lines or not all(_READ_LINE_NUMBER.match(line) for line in lines):
        return None
    return _strip_prefix_per_line(text)


def _strip_prefix_per_line(text: str) -> str:
    """Drop ``Read``'s prefix from whichever lines carry it.

    Per-line (not all-or-nothing) for ``new_text``: a rewritten line has no
    prefix while the copied ones do.
    """
    return "".join(
        _READ_LINE_NUMBER.sub("", line, count=1)
        for line in text.splitlines(keepends=True)
    )


def _describe_missing_match(content: str, old_text: str, path: str) -> str:
    """Explain a failed match, pointing at near-misses when there are any."""
    lines = content.splitlines()
    old_lines = (_strip_read_line_numbers(old_text) or old_text).splitlines()
    if old_lines:
        first_line = old_lines[0]
        near_matches = [
            (i + 1, line) for i, line in enumerate(lines) if first_line in line
        ]
        if near_matches:
            preview = "\n".join(
                f"  Line {num}: {line[:120]}" for num, line in near_matches[:3]
            )
            return (
                f"Error: '{truncate_display(old_text, 80)}' not found in {path}.\n"
                f"Similar lines found:\n{preview}\n"
                f"[SYSTEM SUGGESTION]: old_text must match the file exactly. "
                f"Check for trailing spaces or indentation differences. "
                f"The lines above are shown as the file holds them — copy "
                f"from those, without Read's line-number prefix."
            )
    return (
        f"Error: '{truncate_display(old_text, 80)}' not found in {path}.\n"
        f"[SYSTEM SUGGESTION]: Re-Read the region and copy old_text from it, "
        f"dropping the line-number prefix through the first tab. Do not "
        f"retry with guessed text."
    )


def _describe_ambiguous_match(
    path: str, content: str, actual_old: str, count: int
) -> str:
    """Refuse a count that would change only the first of more matches.

    `str.replace` takes the first *count* matches in file order, so a snippet the
    model took for unique changes whichever copy comes first, and the result
    still reads "1 replacement(s)". Naming the lines lets the model widen
    `old_text` around the one it meant.
    """
    lines = _find_match_lines(content, actual_old)
    shown = ", ".join(str(line) for line in lines[:10])
    more = f" and {len(lines) - 10} more" if len(lines) > 10 else ""
    return (
        f"Error: this edit was not applied to {path}: old_text matches "
        f"{len(lines)} places (lines {shown}{more}), and count={count} would "
        f"change only the first {count}. The file is unchanged.\n"
        "[SYSTEM SUGGESTION]: Add a line next to the place you mean to "
        "old_text, so it matches only there. Pass count=-1 only if every "
        "match should change."
    )


def _find_match_lines(content: str, needle: str) -> list[int]:
    """The 1-based line each match of *needle* starts on, in file order."""
    lines = []
    start = content.find(needle)
    while start != -1:
        lines.append(len(_LINE_BREAK.findall(content, 0, start)) + 1)
        start = content.find(needle, start + len(needle))
    return lines


def _keep_line_break(actual_old: str, new_text: str) -> tuple[str, str]:
    """Give `new_text` the line breaks `actual_old` uses.

    `str.replace` splices text and knows nothing about lines: replacing
    `"first = 1\\n"` with `"first = 100"` joins two lines into a file that no
    longer parses. The break is restored and the result says so.

    A replacement arrives with `\\n` whatever the file uses, because that is how
    `Read` shows every line — the breaks on the inside of it included. So the
    whole replacement takes the region's ending, not just its last one.
    """
    if new_text == actual_old or not new_text:
        return new_text, ""
    ending = _get_trailing_line_break(actual_old)
    if ending is None:
        return new_text, ""
    file_ending = _get_uniform_line_break(actual_old)
    if file_ending is None:
        return _keep_trailing_break(new_text, ending)
    return _keep_region_line_break(new_text, ending, file_ending)


def _keep_region_line_break(
    new_text: str, ending: str, file_ending: str
) -> tuple[str, str]:
    """Give every break in *new_text* the ending the edited region uses.

    A two-line snippet copied from `Read` carries `\\n` inside and at the end,
    so replacing only the trailing one mixes endings in a CRLF file.
    """
    kept = _LINE_BREAK.sub(file_ending, new_text)
    if _get_trailing_line_break(new_text) is None:
        return kept + ending, (
            " — new_text had no trailing newline; old_text's line break was "
            "kept, so the line after it is not joined onto the replacement."
        )
    if kept == new_text:
        return new_text, ""
    return kept, (
        " — new_text's line breaks took the file's own, so this edit does not "
        "mix endings."
    )


def _keep_trailing_break(new_text: str, ending: str) -> tuple[str, str]:
    """Put *ending* on the end of *new_text*, leaving its inner breaks alone.

    The edited region uses more than one line ending, so it names no single one
    to impose on the whole replacement; only the break the splice would eat is
    restored.
    """
    supplied = _get_trailing_line_break(new_text)
    if supplied == ending:
        return new_text, ""
    if supplied is None:
        return new_text + ending, (
            " — new_text had no trailing newline; old_text's line break was "
            "kept, so the line after it is not joined onto the replacement."
        )
    return new_text[: -len(supplied)] + ending, (
        " — new_text ended in a different line break; the file's own was kept."
    )


def _get_trailing_line_break(text: str) -> str | None:
    """The line break ``text`` ends with: CRLF first, then a lone CR, then LF.

    A legacy Mac file's lines end in a bare ``\\r``. `Read` translates that to
    ``\\n``, so a snippet the model copies carries no break while the file's own
    text ends in ``\\r`` — restoring an LF there rewrites the file's line ending,
    and restoring nothing joins the next line onto the replacement.
    """
    for ending in ("\r\n", "\r", "\n"):
        if text.endswith(ending):
            return ending
    return None


def _get_uniform_line_break(text: str) -> str | None:
    """The one line ending *text* uses throughout, or None when it mixes them.

    A region with a single ending names the file's own, and only that is worth
    imposing on a replacement. A region that already mixes them names none.
    """
    endings = set(_LINE_BREAK.findall(text))
    return endings.pop() if len(endings) == 1 else None


def _is_noop(content: str, new_content: str, actual_old: str, new_text: str) -> bool:
    """Whether the edit leaves the file as it is.

    The second test covers an edit already applied once line endings are counted the
    way `Read` shows them: on Windows `write_text` leaves `\\r\\n` on disk, so a
    model's `\\n` never matches byte for byte.
    """
    if content == new_content:
        return True
    return _as_universal_newlines(actual_old) == _as_universal_newlines(new_text)


def _describe_noop(path: str, old_text: str, new_text: str, count: int) -> str:
    """Explain which of three causes made a located match change nothing."""
    if old_text == new_text:
        return (
            f"No changes made to {path}: old_text and new_text are "
            "identical, so this call cannot change the file. "
            "[SYSTEM SUGGESTION]: Do not repeat this call — it will keep "
            "returning this. Re-issue it with a new_text that differs from "
            "old_text, or, if the file already holds the intended content, "
            "move on to the next step."
        )
    if count == 0:
        return (
            f"No changes made to {path}: count=0 asks for zero "
            "replacements. "
            "[SYSTEM SUGGESTION]: Do not repeat this call as-is. Omit "
            "count to replace every occurrence, or pass count=1 to replace "
            "only the first."
        )
    # A fuzzy match whose region already equals new_text.
    return (
        f"No changes made to {path}: the matched region already reads "
        "exactly as new_text, so this edit is already applied — only "
        "whitespace told old_text apart from it. "
        "[SYSTEM SUGGESTION]: Do not repeat this call — it will keep "
        "returning this. Read the file to confirm its current state, then "
        "move on or edit a different region."
    )


def _as_universal_newlines(content: str) -> str:
    """*content* with every line ending a `\\n`, as a reader opening it sees it.

    The observation store keys on that form — `check_observed` reads the file
    with the default translation — while this tool holds the file's own
    bytes, `\\r\\n` included. Recording the bytes would make the next Write
    report a file that changed under it.
    """
    return content.replace("\r\n", "\n").replace("\r", "\n")


def _describe_unparsable_result(
    path: str, abs_path: str, before: str, after: str
) -> str | None:
    """Refuse a result that would break a file which parsed before.

    `post_write_check` reports this too, but only once the bytes are on disk,
    so the caller's next move is repairing a file it never meant to break.
    Checking the candidate first makes the failure atomic. A file that did not
    parse before is left alone: refusing there would trap a caller who is
    fixing the breakage, and a template holding placeholders is not broken.
    """
    if not abs_path.endswith(".py"):
        return None
    reason = _parse_error(after, abs_path)
    if reason is None or _parse_error(before, abs_path) is not None:
        return None
    return (
        f"Error: this edit was not applied to {path}: the result would not "
        f"parse ({reason}). The file is unchanged.\n"
        "[SYSTEM SUGGESTION]: Widen old_text to include the structure the "
        "replacement has to sit in, or fix new_text. Nothing was written, so "
        "what you read earlier is still current — Read again only if you need "
        "to see the exact surrounding text."
    )


def _parse_error(source: str, abs_path: str) -> str | None:
    """Where *source* fails to parse, or None when it parses."""
    try:
        ast.parse(source, filename=abs_path)
    except SyntaxError as e:
        return f"{type(e).__name__}: line {e.lineno}: {e.msg}"
    return None


tag(replace_in_file, Capability.EDIT)
