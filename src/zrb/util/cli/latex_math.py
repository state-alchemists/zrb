"""Turning `$...$` and `$$...$$` LaTeX spans into Unicode text for the terminal.

Fenced blocks and inline code are masked first, so a `$` in a snippet is never
read as math, and a span that cannot be parsed is left exactly as written. A
fence marked `latex` or `tex` is treated as a math block rather than as code.
"""

import re
from functools import lru_cache

from zrb.util.cli.fenced_code import replace_fenced_blocks

_INLINE_CODE = re.compile(r"`[^`\n]*`")
_BLOCK_MATH = re.compile(r"\$\$(.+?)\$\$", re.S)
# Pandoc-style inline-math heuristic: content must not start/end with
# whitespace (rules out "$5 and $10"), must be non-empty, and the closing `$`
# must not be immediately followed by a digit. The content holds no `$`, so each
# opening `$` scans only as far as the next one: an unmatched run of `$` stays
# linear instead of backtracking to the end of the text from every opener.
_INLINE_MATH = re.compile(r"(?<!\$)\$(?!\s)([^$]+?)(?<!\s)\$(?!\$)(?!\d)")

_PLACEHOLDER = "\x00{}\x00"
_PLACEHOLDER_RE = re.compile(r"\x00(\d+)\x00")

# Unicode has no full super/subscript alphabet (no superscript "q"; subscript
# covers only aehiklmnoprstuvx), so a run converts only when every character
# in it has a mapping -- otherwise it's left as pylatexenc's own ASCII output
# (e.g. "x^2" -> "x²", but "x^q" stays "x^q").
_SUPERSCRIPT = {
    **dict(zip("0123456789", "⁰¹²³⁴⁵⁶⁷⁸⁹")),
    "+": "⁺",
    "-": "⁻",
    "=": "⁼",
    "(": "⁽",
    ")": "⁾",
    "a": "ᵃ",
    "b": "ᵇ",
    "c": "ᶜ",
    "d": "ᵈ",
    "e": "ᵉ",
    "f": "ᶠ",
    "g": "ᵍ",
    "h": "ʰ",
    "i": "ⁱ",
    "j": "ʲ",
    "k": "ᵏ",
    "l": "ˡ",
    "m": "ᵐ",
    "n": "ⁿ",
    "o": "ᵒ",
    "p": "ᵖ",
    "r": "ʳ",
    "s": "ˢ",
    "t": "ᵗ",
    "u": "ᵘ",
    "v": "ᵛ",
    "w": "ʷ",
    "x": "ˣ",
    "y": "ʸ",
    "z": "ᶻ",
}
_SUBSCRIPT = {
    **dict(zip("0123456789", "₀₁₂₃₄₅₆₇₈₉")),
    "+": "₊",
    "-": "₋",
    "=": "₌",
    "(": "₍",
    ")": "₎",
    "a": "ₐ",
    "e": "ₑ",
    "h": "ₕ",
    "i": "ᵢ",
    "k": "ₖ",
    "l": "ₗ",
    "m": "ₘ",
    "n": "ₙ",
    "o": "ₒ",
    "p": "ₚ",
    "r": "ᵣ",
    "s": "ₛ",
    "t": "ₜ",
    "u": "ᵤ",
    "v": "ᵥ",
    "x": "ₓ",
}
_SUPER_SUB_RE = re.compile(r"([\^_])(\{[^{}]*\}|[^\s\^_{}]+)")


def convert_math_to_unicode(text: str) -> str:
    """Convert `$...$` / `$$...$$` LaTeX math spans in `text` to Unicode.

    Fenced code blocks and inline code spans are masked out first, so a `$`
    inside code (shell vars, prices in a snippet, ...) is never touched.
    Anything that can't be safely converted (ambiguous "$5 and $10" prose,
    unparseable LaTeX) is left exactly as written.
    """
    try:
        return _convert_unmasked_math(text)
    except Exception:
        return text


def _convert_unmasked_math(text: str) -> str:
    protected: list[str] = []
    tools = _get_latex_tools()

    def mask_fence(raw: str, _fence: str, info_line: str, body: str) -> str:
        info = info_line.strip().split()[0].lower() if info_line.strip() else ""
        if info in ("latex", "tex"):
            rendered = _convert_span(tools, body, body)
            return _mask(protected, rendered if rendered != body else raw)
        return _mask(protected, raw)

    def convert_match(match: re.Match) -> str:
        return _convert_span(tools, match.group(0), match.group(1))

    masked = replace_fenced_blocks(text, mask_fence)
    masked = _INLINE_CODE.sub(lambda m: _mask(protected, m.group(0)), masked)
    masked = _BLOCK_MATH.sub(convert_match, masked)
    masked = _INLINE_MATH.sub(convert_match, masked)
    return _PLACEHOLDER_RE.sub(lambda m: protected[int(m.group(1))], masked)


def _mask(protected: list[str], content: str) -> str:
    protected.append(content)
    return _PLACEHOLDER.format(len(protected) - 1)


def _convert_span(tools: tuple, raw: str, latex_source: str) -> str:
    """Convert one math span's LaTeX source, falling back to `raw`
    (the original span, delimiters included) on any parse/convert
    failure or when the result is suspiciously empty (e.g. an
    unrecognized macro silently dropped instead of raised)."""
    latex_walker, converter = tools
    try:
        walker = latex_walker(latex_source, tolerant_parsing=False)
        nodes, _, _ = walker.get_latex_nodes()
        converted = converter.nodelist_to_text(nodes)
    except Exception:
        return raw
    if not converted.strip() and latex_source.strip():
        return raw
    return _convert_super_sub(converted)


def _convert_super_sub(text: str) -> str:
    """Convert `^exp`/`_sub` runs (as left by pylatexenc, braces already
    stripped) to Unicode super/subscript characters, one run at a time."""

    def _replace(match: re.Match) -> str:
        marker, content = match.group(1), match.group(2)
        if content.startswith("{") and content.endswith("}"):
            content = content[1:-1]
        mapping = _SUPERSCRIPT if marker == "^" else _SUBSCRIPT
        if content and all(ch in mapping for ch in content):
            return "".join(mapping[ch] for ch in content)
        return match.group(0)

    return _SUPER_SUB_RE.sub(_replace, text)


@lru_cache(maxsize=1)
def _get_latex_tools():
    # lazy: heavy third-party
    from pylatexenc.latex2text import LatexNodes2Text
    from pylatexenc.latexwalker import LatexWalker

    return LatexWalker, LatexNodes2Text()
