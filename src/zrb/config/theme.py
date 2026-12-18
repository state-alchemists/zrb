"""Named style-theme presets for the CLI and LLM UI.

``CFG.THEME`` (the ``THEME`` env var) selects a theme; each themed style knob takes
its default from it via :func:`theme_default`. An explicitly set style env
still wins. Must not import config (cycle). See :func:`register_theme` and
``examples/themes/``.
"""

from __future__ import annotations

import logging

_LOGGER = logging.getLogger(__name__)

DEFAULT_THEME = "dark"

_WARNED_UNKNOWN: set[str] = set()

# "dark" is what a default install renders. "light" is a dark-on-light variant
# that avoids pale-on-white foregrounds (no bright yellow, near-white text).
_DARK: dict[str, str] = {
    # LLM UI (prompt_toolkit style strings)
    "LLM_UI_STYLE_TITLE_BAR": "#ffffff",
    "LLM_UI_STYLE_TITLE_BAR_BG": "ansipurple",
    "LLM_UI_STYLE_INFO_BAR": "#ffffff",
    "LLM_UI_STYLE_FRAME": "#888888",
    "LLM_UI_STYLE_FRAME_LABEL": "#ffff00",
    "LLM_UI_STYLE_INPUT_FRAME": "#888888",
    "LLM_UI_STYLE_THINKING": "ansigreen",
    "LLM_UI_STYLE_CONFIRMATION": "ansiyellow",
    "LLM_UI_STYLE_FAINT": "#888888",
    "LLM_UI_STYLE_OUTPUT_FIELD": "#eeeeee",
    "LLM_UI_STYLE_INPUT_FIELD": "#eeeeee",
    "LLM_UI_STYLE_TEXT": "#eeeeee",
    "LLM_UI_STYLE_STATUS": "ansiwhite",
    "LLM_UI_STYLE_BOTTOM_TOOLBAR": "noinherit",
    "LLM_UI_STYLE_CHOICE_BG": "#1f1f1f",
    "LLM_UI_STYLE_CHOICE_SELECTED_BG": "#264f78",
    "LLM_UI_STYLE_MODE_NORMAL": "fg:ansigreen",
    "LLM_UI_STYLE_MODE_ACCEPT_EDITS": "fg:ansiyellow bold",
    "LLM_UI_STYLE_MODE_PLAN": "fg:ansiblue bold",
    "LLM_UI_STYLE_MODE_YOLO": "fg:ansired bold",
    "LLM_UI_STYLE_MODE_CUSTOM": "fg:ansiyellow bold",
    "LLM_UI_STYLE_INFO_YOLO_ON": "ansired",
    "LLM_UI_STYLE_INFO_YOLO_PARTIAL": "ansiyellow",
    "LLM_UI_STYLE_INFO_YOLO_OFF": "ansigreen",
    "LLM_UI_STYLE_INFO_PLAN_ON": "ansiblue",
    "LLM_UI_STYLE_INFO_PLAN_OFF": "ansigreen",
    # Markdown rendering (Rich style strings)
    "LLM_UI_STYLE_MARKDOWN_LINK": "bold bright_cyan underline",
    "LLM_UI_STYLE_MARKDOWN_LINK_URL": "italic bright_cyan underline",
    "LLM_UI_STYLE_MARKDOWN_H1": "bold magenta",
    "LLM_UI_STYLE_MARKDOWN_CODE": "bold white",
    # CLI semantic colors/styles (Rich color names)
    "CLI_COLOR_WARNING": "yellow",
    "CLI_STYLE_WARNING": "bold",
    "CLI_COLOR_ERROR": "red",
    "CLI_STYLE_ERROR": "bold",
    "CLI_COLOR_SUCCESS": "green",
    "CLI_STYLE_SUCCESS": "",
    "CLI_COLOR_HIGHLIGHT": "yellow",
    "CLI_STYLE_HIGHLIGHT": "bold",
    "CLI_COLOR_INFO": "cyan",
    "CLI_STYLE_INFO": "",
    "CLI_COLOR_MUTED": "",
    "CLI_STYLE_MUTED": "faint",
    "CLI_COLOR_TODO_PROJECT": "yellow",
    "CLI_COLOR_TODO_CONTEXT": "cyan",
    "CLI_COLOR_TODO_KEYVAL": "magenta",
}

_LIGHT: dict[str, str] = {
    # LLM UI — dark foregrounds on a light terminal; the title bar keeps its own
    # colored band (white on blue) so it stays legible regardless of terminal bg.
    "LLM_UI_STYLE_TITLE_BAR": "#ffffff",
    "LLM_UI_STYLE_TITLE_BAR_BG": "ansiblue",
    "LLM_UI_STYLE_INFO_BAR": "#1a1a1a",
    "LLM_UI_STYLE_FRAME": "#999999",
    "LLM_UI_STYLE_FRAME_LABEL": "#0057d8",
    "LLM_UI_STYLE_INPUT_FRAME": "#999999",
    "LLM_UI_STYLE_THINKING": "ansigreen",
    "LLM_UI_STYLE_CONFIRMATION": "#b58900",
    "LLM_UI_STYLE_FAINT": "#999999",
    "LLM_UI_STYLE_OUTPUT_FIELD": "#1a1a1a",
    "LLM_UI_STYLE_INPUT_FIELD": "#1a1a1a",
    "LLM_UI_STYLE_TEXT": "#1a1a1a",
    "LLM_UI_STYLE_STATUS": "ansiblack",
    "LLM_UI_STYLE_BOTTOM_TOOLBAR": "noinherit",
    "LLM_UI_STYLE_CHOICE_BG": "#e8e8e8",
    "LLM_UI_STYLE_CHOICE_SELECTED_BG": "#b3d4fc",
    "LLM_UI_STYLE_MODE_NORMAL": "fg:ansigreen",
    "LLM_UI_STYLE_MODE_ACCEPT_EDITS": "fg:#b58900 bold",
    "LLM_UI_STYLE_MODE_PLAN": "fg:ansiblue bold",
    "LLM_UI_STYLE_MODE_YOLO": "fg:ansired bold",
    "LLM_UI_STYLE_MODE_CUSTOM": "fg:#b58900 bold",
    "LLM_UI_STYLE_INFO_YOLO_ON": "ansired",
    "LLM_UI_STYLE_INFO_YOLO_PARTIAL": "#b58900",
    "LLM_UI_STYLE_INFO_YOLO_OFF": "ansigreen",
    "LLM_UI_STYLE_INFO_PLAN_ON": "ansiblue",
    "LLM_UI_STYLE_INFO_PLAN_OFF": "ansigreen",
    # Markdown rendering
    "LLM_UI_STYLE_MARKDOWN_LINK": "bold blue underline",
    "LLM_UI_STYLE_MARKDOWN_LINK_URL": "italic blue underline",
    "LLM_UI_STYLE_MARKDOWN_H1": "bold magenta",
    "LLM_UI_STYLE_MARKDOWN_CODE": "bold #af005f",
    # CLI semantic colors/styles — ANSI names only; avoid pale yellow/cyan
    # on white.
    "CLI_COLOR_WARNING": "red",
    "CLI_STYLE_WARNING": "bold",
    "CLI_COLOR_ERROR": "red",
    "CLI_STYLE_ERROR": "bold",
    "CLI_COLOR_SUCCESS": "green",
    "CLI_STYLE_SUCCESS": "",
    "CLI_COLOR_HIGHLIGHT": "blue",
    "CLI_STYLE_HIGHLIGHT": "bold",
    "CLI_COLOR_INFO": "blue",
    "CLI_STYLE_INFO": "",
    "CLI_COLOR_MUTED": "",
    "CLI_STYLE_MUTED": "faint",
    "CLI_COLOR_TODO_PROJECT": "magenta",
    "CLI_COLOR_TODO_CONTEXT": "blue",
    "CLI_COLOR_TODO_KEYVAL": "magenta",
}

THEMES: dict[str, dict[str, str]] = {"dark": _DARK, "light": _LIGHT}


def register_theme(name: str, values: dict[str, str]) -> None:
    """Register (or replace) a named theme preset.

    *values* maps style-knob names to defaults, layered on the ``dark``
    palette, so a partial theme lists only what it changes. In ``zrb_init.py``::

        from zrb.config.theme import register_theme

        # Only override what differs from dark; the rest is inherited.
        register_theme("solarized", {
            "CLI_COLOR_INFO": "cyan",
            "LLM_UI_STYLE_TEXT": "#657b83",
        })
        # then: export ENV_PREFIX_THEME=solarized

    Keys are ``LLM_UI_STYLE_*`` / ``CLI_COLOR_*`` / ``CLI_STYLE_*`` names;
    values are prompt_toolkit style strings (TUI), Rich style strings
    (``LLM_UI_STYLE_MARKDOWN_*``), or ANSI color/style names from
    ``zrb.util.cli.style`` (``CLI_COLOR_*`` / ``CLI_STYLE_*``).
    """
    THEMES[name] = {**_DARK, **values}


def get_theme(name: str) -> dict[str, str]:
    """Return the palette for *name*; an unknown name warns and falls back
    to :data:`DEFAULT_THEME`."""
    theme = THEMES.get(name)
    if theme is None:
        # Warn once per name, marking seen *before* logging: the root logger's
        # formatter styles the record via themed CLI_COLOR_* knobs, which
        # re-enter get_theme(name) — the guard breaks that recursion.
        if name not in _WARNED_UNKNOWN:
            _WARNED_UNKNOWN.add(name)
            _LOGGER.warning(
                "Unknown theme %r; falling back to %r. Known themes: %s",
                name,
                DEFAULT_THEME,
                sorted(THEMES),
            )
        return THEMES[DEFAULT_THEME]
    return theme


def theme_value(name: str, key: str) -> str:
    """Resolve a single *key* under theme *name* (``""`` if absent)."""
    return get_theme(name).get(key, "")


def theme_default(key: str):
    """Return an ``EnvField`` factory for the active theme's *key*."""
    return lambda host: theme_value(host.THEME, key)
