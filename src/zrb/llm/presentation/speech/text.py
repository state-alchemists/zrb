"""Turning a markdown reply into text worth reading aloud."""

from __future__ import annotations

import json
import re
from fnmatch import fnmatchcase

from zrb.llm.contracts.util.spoken import has_spoken_block, is_spoken_block_closed

_FENCE_RE = re.compile(r"(```|~~~).*?\1", re.DOTALL)
# A fence opening a line with no close runs to the end: a reply cut mid-code.
_UNCLOSED_FENCE_RE = re.compile(r"^[ \t]*(```|~~~).*\Z", re.DOTALL | re.MULTILINE)
_STRAY_MARKER_RE = re.compile(r"`+|~{3,}")
_INLINE_CODE_RE = re.compile(r"`([^`]*)`")
_TABLE_ROW_RE = re.compile(r"^\s*\|.*\|\s*$", re.MULTILINE)
# A table's separator row, with or without outer pipes: `--- | :---:`.
_TABLE_SEPARATOR_RE = re.compile(r"^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)+\|?\s*$")
_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
# Balanced parentheses belong to the URL; trailing punctuation to the sentence.
_URL_RE = re.compile(r"<?https?://(?:[^\s<>()]|\([^\s<>()]*\))+(?<![.,;:!?])>?")
_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s*", re.MULTILINE)
_QUOTE_RE = re.compile(r"^\s{0,3}>\s?", re.MULTILINE)
# The line that opens a blockquote, and the lines that begin something else and
# so cannot be a lazy continuation of one.
_QUOTE_START_RE = re.compile(r"^[ \t]{0,3}>")
_LIST_ITEM_RE = re.compile(r"^[ \t]{0,3}(?:[-*+]|\d+[.)])[ \t]")
_RULE_RE = re.compile(r"^\s*([-*_])(\s*\1){2,}\s*$", re.MULTILINE)
_BULLET_RE = re.compile(r"^\s*[-*+]\s+", re.MULTILINE)
# Emphasis markers, matched as pairs and never inside a word, so
# `set_app_name` and `2 * 3` survive. `__strong__` is left alone on purpose:
# it is indistinguishable from the dunder in `__init__.py`.
_EMPHASIS_RES = (
    re.compile(r"(?<!\*)\*\*(?=\S)(.+?)(?<=\S)\*\*(?!\*)", re.DOTALL),
    re.compile(r"(?<!~)~~(?=\S)(.+?)(?<=\S)~~(?!~)", re.DOTALL),
    re.compile(r"(?<![\w*])\*(?=[^\s*])(.+?)(?<=\S)\*(?![\w*])"),
    re.compile(r"(?<![\w_])_(?=[^\s_])(.+?)(?<=\S)_(?![\w_])", re.DOTALL),
)
# espeak-ng reads some emoji aloud ("smiling face").
_NON_SPEECH_RE = re.compile(
    "[\U0001f300-\U0001faff\U00002600-\U000027bf\U0001f1e6-\U0001f1ff]"
)


# How long a reply may say and still be heard whole: roughly three sentences at
# a speaking pace, or twenty seconds of listening.
WHOLE_READ_OK_CHARS = 400


def clean_for_speech(text: str) -> str:
    """Reduce markdown to speakable prose: no code, tables, URLs or markup.

    Fences go before inline code, and links before bare URLs, or the triple
    backticks and link labels are mangled.
    """
    text = _FENCE_RE.sub(" ", text)
    text = _UNCLOSED_FENCE_RE.sub(" ", text)
    text = _LINK_RE.sub(r"\1", text)
    text = _URL_RE.sub(" ", text)
    text = _strip_tables(text)
    text = _TABLE_ROW_RE.sub(" ", text)
    text = _INLINE_CODE_RE.sub(r"\1", text)
    text = _STRAY_MARKER_RE.sub("", text)
    text = _RULE_RE.sub("", text)
    text = _HEADING_RE.sub("", text)
    text = _QUOTE_RE.sub("", text)
    text = _BULLET_RE.sub("", text)
    for emphasis in _EMPHASIS_RES:
        text = emphasis.sub(r"\1", text)
    text = _NON_SPEECH_RE.sub("", text)
    text = text.replace("→", " to ").replace("—", ", ").replace("–", ", ")
    # Paragraph breaks become sentence pauses.
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"([.!?:;,]?) ?\n\s*\n+", lambda m: (m.group(1) or ".") + "\n", text)
    text = re.sub(r"\s*\n\s*", " ", text)
    text = re.sub(r"\.{2,}", ".", text)
    text = re.sub(r"\s+([.,;:!?])", r"\1", text)
    return text.strip()


def is_table_line(line: str) -> bool:
    """Whether *line* is a table's row or its separator row."""
    return bool(_TABLE_ROW_RE.match(line) or _TABLE_SEPARATOR_RE.match(line))


def is_quote_line(line: str) -> bool:
    """Whether *line* opens a blockquote."""
    return bool(_QUOTE_START_RE.match(line))


def is_quote_continuation(line: str) -> bool:
    """Whether *line* is pulled into the quote above it rather than beginning
    anything of its own: prose, with no marker, that the paragraph swallows."""
    stripped = line.lstrip(" \t")
    if not stripped or stripped.startswith(("```", "~~~")):
        return False
    if _QUOTE_START_RE.match(line) or _HEADING_RE.match(line):
        return False
    if _LIST_ITEM_RE.match(line) or _BULLET_RE.match(line):
        return False
    return not _RULE_RE.match(line)


def without_blockquotes(text: str) -> str:
    """*text* with the paragraphs it quoted taken out.

    A quote in a reply is typography: set off on screen, never read aloud. Only
    a `<spoken>` block reaches the ear, so a reply that opens no block is read
    whole except for the paragraphs it quoted — quoting the changelog is not
    asking to have the changelog read out. A quote *inside* a block is left
    alone: there the model asked for it.

    A quoted paragraph keeps absorbing the lines under it that carry no `>`,
    which is how markdown's lazy continuation works, so those go too; anything
    that begins a block of its own — a heading, a list item, a fence, a rule, a
    blank line — ends the quote there.
    """
    kept: list[str] = []
    is_quoted = False
    for line in text.split("\n"):
        if _QUOTE_START_RE.match(line):
            is_quoted = True
            continue
        if is_quoted and is_quote_continuation(line):
            continue
        is_quoted = False
        kept.append(line)
    return "\n".join(kept)


def needs_spoken_block(text: str) -> bool:
    """Whether *text* should have marked a `<spoken>` block and did not.

    A reply that opens one and closes it needs nothing more, even an empty one:
    it has said what the ear gets. One that opens none is read whole — the
    *cleaned* text below is what the voice receives — so it costs something when
    that text runs past `WHOLE_READ_OK_CHARS`, or when the reply leans on what
    the cleaning throws away: a table's numbers, a fenced block's command. The
    listener is left with a sentence pointing at nothing.

    One left open is neither: the voice reads from the tag to the end of the
    reply, so the detail the block was for is said aloud as well.

    Both measures come from the text minus what the reply quoted: a quoted log
    is shown and never said, and counting it would report a reply too long to
    listen to when the listener hears one line.
    """
    if has_spoken_block(text):
        # A block left open is read as the rest of the reply too, so the detail
        # it was for reaches the ear: a miss costs less than that.
        return not is_spoken_block_closed(text)
    unquoted = without_blockquotes(text)
    return _has_eye_only_structure(unquoted) or (
        len(clean_for_speech(unquoted)) > WHOLE_READ_OK_CHARS
    )


def _has_eye_only_structure(text: str) -> bool:
    """Whether *text* holds a table or a fence, which `clean_for_speech` removes:
    the ear hears what surrounds it and nothing of it."""
    lines = text.split("\n")
    if any(is_table_line(line) for line in lines):
        return True
    return any(line.lstrip(" \t").startswith(("```", "~~~")) for line in lines)


def _strip_tables(text: str) -> str:
    """Drop every table: its header, separator and pipe-separated rows."""
    kept: list[str] = []
    in_table = False
    for line in text.split("\n"):
        if _TABLE_SEPARATOR_RE.match(line):
            if kept and "|" in kept[-1]:
                kept.pop()  # the header row
            in_table = True
            continue
        if in_table and "|" in line:
            continue
        in_table = False
        kept.append(line)
    return "\n".join(kept)


def fill_template(template: str, **values: str) -> str:
    """*template* with each ``{name}`` in *values* replaced. Other braces
    are left as written, so a configured phrase needs no escaping. One pass:
    a value that itself holds ``{name}`` is not filled in again."""
    if not values:
        return template
    names = "|".join(re.escape(name) for name in values)
    return re.sub(
        "\\{(" + names + ")\\}", lambda match: values[match.group(1)], template
    )


#: Longest argument value a phrase interpolates. A spoken line broken by a
#: four-hundred-character path is worse than one that names the file's role,
#: and the value is there to orient a listener, not to read the call back.
ARGUMENT_MAX_CHARS = 80

#: A name a phrase may interpolate, and the shape a tool's arguments take: an
#: identifier, so `fill_template` can take them as keywords.
_ARGUMENT_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_PLACEHOLDER = re.compile(r"\{[A-Za-z_][A-Za-z0-9_]*\}")


def tool_arguments(args: object) -> dict[str, object]:
    """A tool call's *args* as a mapping, in either shape a provider sends:
    the dict, or the JSON string it streamed. Empty for neither, and for a
    string that is not JSON — arguments nobody can parse name nothing."""
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except ValueError:
            return {}
    return args if isinstance(args, dict) else {}


def argument_words(args: object) -> dict[str, str]:
    """The values a phrase may interpolate from a call's arguments: each
    identifier-named one that holds text, cut to `ARGUMENT_MAX_CHARS`.

    Only strings, because ``{count}`` or ``{recursive}`` in a spoken line is a
    value the ear has no use for. An empty one is left out rather than filled
    with nothing: "Editing ." names no file."""
    words: dict[str, str] = {}
    for name, value in tool_arguments(args).items():
        if not _ARGUMENT_NAME.fullmatch(name):
            continue
        if not isinstance(value, str) or not value.strip():
            continue
        words[name] = value.strip()[:ARGUMENT_MAX_CHARS]
    return words


def match_tool_phrase(
    tool: str | None, phrases: dict[str, str], args: object = None
) -> str | None:
    """The phrase of the first pattern in *phrases* matching *tool* (``*``
    and ``?`` wildcards; ``""`` matches no tool name), its ``{tool}`` and any
    argument it names filled in from *args*; ``None`` when none matches.

    A phrase naming an argument the call does not carry is not used: it would
    be read out with a brace in it, so the next matching pattern gets its turn
    (which is why ``"*"`` belongs at the end of a configured map).
    """
    name = tool or ""
    values = argument_words(args)
    # Whatever an argument calls itself, `{tool}` is the tool's name.
    values["tool"] = name
    for pattern, phrase in phrases.items():
        if not fnmatchcase(name, pattern):
            continue
        filled = fill_template(phrase, **values)
        if _PLACEHOLDER.search(filled):
            continue
        return filled
    return None
