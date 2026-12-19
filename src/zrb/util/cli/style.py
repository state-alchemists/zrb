"""ANSI styling for the CLI: the colour and attribute codes, and the named knobs built on them.

A sequence is emitted only when colour is enabled, which `NO_COLOR`,
`FORCE_COLOR` and a TTY check decide; `set_color_enabled` pins the terminal
half for code that renders to a terminal through a pipe. The muted, warning and
error shades take their colour and attribute from config.
"""

import os
import re
import sys
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from zrb.config.config import Config

BLACK = 30
RED = 31
GREEN = 32
YELLOW = 33
BLUE = 34
MAGENTA = 35
CYAN = 36
WHITE = 37
BRIGHT_BLACK = 90
BRIGHT_RED = 91
BRIGHT_GREEN = 92
BRIGHT_YELLOW = 93
BRIGHT_BLUE = 94
BRIGHT_MAGENTA = 95
BRIGHT_CYAN = 96
BRIGHT_WHITE = 97

VALID_COLORS = [
    BLACK,
    RED,
    GREEN,
    YELLOW,
    BLUE,
    MAGENTA,
    CYAN,
    WHITE,
    BRIGHT_BLACK,
    BRIGHT_RED,
    BRIGHT_GREEN,
    BRIGHT_YELLOW,
    BRIGHT_BLUE,
    BRIGHT_MAGENTA,
    BRIGHT_CYAN,
    BRIGHT_WHITE,
]

BG_BLACK = 40
BG_RED = 41
BG_GREEN = 42
BG_YELLOW = 43
BG_BLUE = 44
BG_MAGENTA = 45
BG_CYAN = 46
BG_WHITE = 47
BG_BRIGHT_BLACK = 100
BG_BRIGHT_RED = 101
BG_BRIGHT_GREEN = 102
BG_BRIGHT_YELLOW = 103
BG_BRIGHT_BLUE = 104
BG_BRIGHT_MAGENTA = 105
BG_BRIGHT_CYAN = 106
BG_BRIGHT_WHITE = 107

VALID_BACKGROUNDS = [
    BG_BLACK,
    BG_RED,
    BG_GREEN,
    BG_YELLOW,
    BG_BLUE,
    BG_MAGENTA,
    BG_CYAN,
    BG_WHITE,
    BG_BRIGHT_BLACK,
    BG_BRIGHT_RED,
    BG_BRIGHT_GREEN,
    BG_BRIGHT_YELLOW,
    BG_BRIGHT_BLUE,
    BG_BRIGHT_MAGENTA,
    BG_BRIGHT_CYAN,
    BG_BRIGHT_WHITE,
]

BOLD = 1  # Bold or increased intensity
FAINT = 2  # Faint, decreased intensity, or dim
ITALIC = 3  # Italicized (not widely supported)
UNDERLINE = 4
BLINK_SLOW = 5  # Slow blink (less than 150 per minute)
BLINK_FAST = 6  # Rapid blink (MS-DOS style, not widely supported)
REVERSED = 7  # Image negative, swap foreground and background colors
HIDE = 8  # Conceal (not widely supported)
CROSSED_OUT = 9  # Crossed-out or strike-through text

VALID_STYLES = [
    BOLD,
    FAINT,
    ITALIC,
    UNDERLINE,
    BLINK_SLOW,
    BLINK_FAST,
    REVERSED,
    HIDE,
    CROSSED_OUT,
]

ICONS = [
    "🐶",
    "🐱",
    "🐭",
    "🐹",
    "🦊",
    "🐻",
    "🐨",
    "🐯",
    "🦁",
    "🐮",
    "🐷",
    "🍎",
    "🍐",
    "🍊",
    "🍋",
    "🍌",
    "🍉",
    "🍇",
    "🍓",
    "🍈",
    "🍒",
    "🍑",
]


def remove_style(text: str) -> str:
    ansi_escape = re.compile(r"\x1B[@-_][0-?]*[ -/]*[@-~]")
    return ansi_escape.sub("", text)


# What is left when a selection cuts a style sequence in half: the parameters
# without the escape that opens them, or the escape without a closing byte.
_STYLE_REMAINDER_HEAD = re.compile(r"^\[[0-9;]*m")
_TRUNCATED_STYLE_TAIL = re.compile(r"\x1B(\[[0-9;]*)?$")


def remove_selection_style(raw_text: str, start: int, text: str) -> str:
    """Strip styling from a copied selection.

    `text` is the selection prompt-toolkit took out of `raw_text` at `start`.
    A selection can be cut inside a style sequence: mouse selection maps screen
    cells back to buffer positions, and the `ESC` that opens a sequence occupies
    no column at all, so a drag beginning at a colour boundary can start one
    character *after* it. What survives is a parameter list with no escape in
    front of it (`[0m`), or an escape with no terminating byte, and
    `remove_style` must leave both alone — it only knows whole sequences.

    The orphan at the head goes only when `raw_text` proves the cut happened, so
    a selection of text that merely looks like a remainder keeps every
    character.
    """
    stripped = remove_style(text)
    if start > 0 and raw_text[start - 1] == "\x1b":
        stripped = _STYLE_REMAINDER_HEAD.sub("", stripped)
    return _TRUNCATED_STYLE_TAIL.sub("", stripped)


def stylize(
    text: str,
    color: int | None = None,
    background: int | None = None,
    style: int | None = None,
):
    if not is_color_enabled():
        return text
    code_parts = []
    if style is not None and style in VALID_STYLES:
        code_parts.append(str(style))
    if color is not None and color in VALID_COLORS:
        code_parts.append(str(color))
    if background is not None and background in VALID_BACKGROUNDS:
        code_parts.append(str(background))
    if len(code_parts) > 0:
        return "\033[" + ";".join(code_parts) + "m" + text + "\033[0m"
    return text


def is_color_enabled() -> bool:
    """Whether to emit ANSI styling.

    Any non-empty ``NO_COLOR`` disables it (no-color.org) and ``FORCE_COLOR``
    enables it; otherwise it is on while stdout or stderr is a terminal, so
    redirected and piped runs stay plain.
    """
    if os.environ.get("NO_COLOR"):
        return False
    if os.environ.get("FORCE_COLOR"):
        return True
    if _terminal_override is not None:
        return _terminal_override
    return any(_is_terminal(stream) for stream in (sys.stdout, sys.stderr))


_terminal_override: bool | None = None


def set_color_enabled(enabled: bool | None) -> None:
    """Pin the terminal half of `is_color_enabled`; `None` restores detection.

    For code that points fd 1/2 at a pipe it renders back to the terminal
    itself (the chat TUI's stream capture): the pipe is not a TTY, but the
    output still ends up on one. `NO_COLOR` and `FORCE_COLOR` still win.
    """
    global _terminal_override
    _terminal_override = enabled


def stylize_section_header(text: str):
    return stylize(f" {text} ", color=BLACK, background=BG_WHITE, style=UNDERLINE)


def stylize_green(text: str):
    return stylize(text, color=GREEN)


def stylize_blue(text: str):
    return stylize(text, color=BLUE)


def stylize_cyan(text: str):
    return stylize(text, color=CYAN)


def stylize_magenta(text: str):
    return stylize(text, color=MAGENTA)


def stylize_yellow(text: str):
    return stylize(text, color=YELLOW)


def stylize_red(text: str):
    return stylize(text, color=RED)


_COLOR_NAME_MAP: dict[str, int] = {
    "black": BLACK,
    "red": RED,
    "green": GREEN,
    "yellow": YELLOW,
    "blue": BLUE,
    "magenta": MAGENTA,
    "cyan": CYAN,
    "white": WHITE,
    "bright_black": BRIGHT_BLACK,
    "bright_red": BRIGHT_RED,
    "bright_green": BRIGHT_GREEN,
    "bright_yellow": BRIGHT_YELLOW,
    "bright_blue": BRIGHT_BLUE,
    "bright_magenta": BRIGHT_MAGENTA,
    "bright_cyan": BRIGHT_CYAN,
    "bright_white": BRIGHT_WHITE,
}

_STYLE_NAME_MAP: dict[str, int] = {
    "bold": BOLD,
    "faint": FAINT,
    "italic": ITALIC,
    "underline": UNDERLINE,
    "blink_slow": BLINK_SLOW,
    "blink_fast": BLINK_FAST,
    "reversed": REVERSED,
    "hide": HIDE,
    "crossed_out": CROSSED_OUT,
}


def stylize_muted(text: str) -> str:
    cfg = _get_style_config()
    return stylize(
        text,
        color=_resolve_color(cfg.CLI_COLOR_MUTED),
        style=_resolve_style(cfg.CLI_STYLE_MUTED),
    )


def stylize_faint(text: str) -> str:
    return stylize_muted(text)


def stylize_log(text: str) -> str:
    return stylize_muted(text)


def stylize_warning(text: str) -> str:
    cfg = _get_style_config()
    return stylize(
        text,
        color=_resolve_color(cfg.CLI_COLOR_WARNING),
        style=_resolve_style(cfg.CLI_STYLE_WARNING),
    )


def stylize_error(text: str) -> str:
    cfg = _get_style_config()
    return stylize(
        text,
        color=_resolve_color(cfg.CLI_COLOR_ERROR),
        style=_resolve_style(cfg.CLI_STYLE_ERROR),
    )


def stylize_success(text: str) -> str:
    cfg = _get_style_config()
    return stylize(
        text,
        color=_resolve_color(cfg.CLI_COLOR_SUCCESS),
        style=_resolve_style(cfg.CLI_STYLE_SUCCESS),
    )


def stylize_highlight(text: str) -> str:
    cfg = _get_style_config()
    return stylize(
        text,
        color=_resolve_color(cfg.CLI_COLOR_HIGHLIGHT),
        style=_resolve_style(cfg.CLI_STYLE_HIGHLIGHT),
    )


def stylize_info(text: str) -> str:
    cfg = _get_style_config()
    return stylize(
        text,
        color=_resolve_color(cfg.CLI_COLOR_INFO),
        style=_resolve_style(cfg.CLI_STYLE_INFO),
    )


def stylize_todo_project(text: str) -> str:
    cfg = _get_style_config()
    return stylize(text, color=_resolve_color(cfg.CLI_COLOR_TODO_PROJECT))


def stylize_todo_context(text: str) -> str:
    cfg = _get_style_config()
    return stylize(text, color=_resolve_color(cfg.CLI_COLOR_TODO_CONTEXT))


def stylize_todo_keyval(text: str) -> str:
    cfg = _get_style_config()
    return stylize(text, color=_resolve_color(cfg.CLI_COLOR_TODO_KEYVAL))


def _is_terminal(stream: Any) -> bool:
    try:
        return stream is not None and stream.isatty()
    except (AttributeError, ValueError):
        return False


def _resolve_color(name: str) -> int | None:
    return _COLOR_NAME_MAP.get(name.lower().strip()) if name else None


def _resolve_style(name: str) -> int | None:
    return _STYLE_NAME_MAP.get(name.lower().strip()) if name else None


def _get_style_config() -> "Config":
    # lazy: zrb internal (heavy via transitive — CFG composes 15 mixins)
    from zrb.config.config import CFG

    return CFG
