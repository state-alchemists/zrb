"""LLM UI runtime settings."""

from __future__ import annotations

from zrb.config.env_field import EnvField, on_off
from zrb.util.string.conversion import to_boolean


class LLMUIRuntimeMixin:
    ENV_PREFIX: str

    def __init__(self):
        self.DEFAULT_LLM_UI_STATUS_INTERVAL: str = "1000"
        self.DEFAULT_LLM_UI_LONG_STATUS_INTERVAL: str = "60000"
        self.DEFAULT_LLM_UI_REFRESH_INTERVAL: str = "3000"
        self.DEFAULT_LLM_UI_MIN_REDRAW_INTERVAL: str = "50"
        self.DEFAULT_LLM_UI_FLUSH_INTERVAL: str = "500"
        self.DEFAULT_LLM_UI_MAX_BUFFER_SIZE: str = "2000"
        self.DEFAULT_LLM_UI_PASTE_MERGE_WINDOW: str = "100"
        self.DEFAULT_LLM_UI_SHOW_RUNTIME_TIMERS_ENABLED: str = "on"
        self.DEFAULT_LLM_UI_MOUSE_SUPPORT_ENABLED: str = "on"
        super().__init__()

    LLM_UI_STATUS_INTERVAL = EnvField(
        int, doc="Interval in milliseconds for UI status checks."
    )

    LLM_UI_LONG_STATUS_INTERVAL = EnvField(
        int, doc="Interval in milliseconds for long-running UI status checks."
    )

    LLM_UI_REFRESH_INTERVAL = EnvField(
        int, doc="Interval in milliseconds between idle repaints of the pane."
    )

    LLM_UI_MIN_REDRAW_INTERVAL = EnvField(
        int,
        doc="Shortest gap in milliseconds between two repaints caused by "
        "streamed output. Each repaint lays the whole screen out again, so a "
        "chunk-per-repaint stream keeps a core busy and floods the terminal "
        "(and tmux) with output; 50 caps it at 20 repaints a second. Only the "
        "transcript waits: typing, the cursor and panels repaint at once.",
    )

    LLM_UI_FLUSH_INTERVAL = EnvField(
        int, doc="Interval in milliseconds for UI buffer flush."
    )

    LLM_UI_MAX_BUFFER_SIZE = EnvField(int, doc="Maximum buffer size for UI output.")

    LLM_UI_PASTE_MERGE_WINDOW = EnvField(
        int,
        doc="Merge user messages submitted within this many milliseconds of the "
        "previous one into a single queued message — heals multi-line pastes that "
        "a terminal without bracketed paste split into one submit per line. "
        "Set to 0 to disable.",
    )

    LLM_UI_SHOW_RUNTIME_TIMERS_ENABLED = EnvField(
        to_boolean,
        serialize=on_off,
        doc="Show how long zrb has been working on the current turn, and how "
        "long the running tool call has taken, in the status bar.",
    )

    LLM_UI_MOUSE_SUPPORT_ENABLED = EnvField(
        to_boolean,
        serialize=on_off,
        doc="Let the full-screen chat read the mouse: wheel scrolling, clicks "
        "and drag selection inside its panes. Mouse reporting takes the mouse "
        "from the terminal (iTerm2, tmux), so its own scrolling and text "
        "selection stop working while zrb is open; turn it off to get them back.",
    )
