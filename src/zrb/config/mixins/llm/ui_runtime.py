"""LLM UI runtime settings."""

from __future__ import annotations

from zrb.config.env_field import EnvField, on_off
from zrb.util.string.conversion import to_boolean

# What `LLM_UI_LOW_POWER_ENABLED` decides, in env form: the one place the
# preset's values live. A setting named here reads its value from this table
# while the preset is on and nothing sets it on its own; every other setting is
# untouched. Add a setting by listing it here and giving its `EnvField`
# `default_factory=lambda c: get_low_power_default(c, "<NAME>")`.
LOW_POWER_DEFAULTS: dict[str, str] = {
    "LLM_UI_ACTIVE_REFRESH_INTERVAL": "1000",
    "LLM_UI_MIN_REDRAW_INTERVAL": "500",
    "LLM_UI_TRANSCRIPT_MAX_CHARS": "200000",
    "LLM_UI_MOUSE_SUPPORT_ENABLED": "off",
    "LLM_SESSION_MESSAGE_POLL_INTERVAL": "5000",
}


def get_low_power_default(config: object, name: str) -> str:
    """*name*'s default under *config*, which is the preset's value when
    `LLM_UI_LOW_POWER_ENABLED` is on, else its `DEFAULT_<name>`.

    It runs only while no environment variable sets *name* (`EnvField` asks for
    the default last), so a setting made on its own always wins.
    """
    if getattr(config, "LLM_UI_LOW_POWER_ENABLED") and name in LOW_POWER_DEFAULTS:
        return LOW_POWER_DEFAULTS[name]
    return getattr(config, f"DEFAULT_{name}")


class LLMUIRuntimeMixin:
    ENV_PREFIX: str

    def __init__(self):
        self.DEFAULT_LLM_UI_STATUS_INTERVAL: str = "1000"
        self.DEFAULT_LLM_UI_LONG_STATUS_INTERVAL: str = "60000"
        self.DEFAULT_LLM_UI_REFRESH_INTERVAL: str = "3000"
        # 300 caps streamed output at about 3 repaints a second; the transcript
        # is text arriving, which reads the same at 3 as at 10 frames a second.
        self.DEFAULT_LLM_UI_MIN_REDRAW_INTERVAL: str = "300"
        self.DEFAULT_LLM_UI_ACTIVE_REFRESH_INTERVAL: str = "500"
        # Every appended chunk re-sets the whole document, so a repaint costs
        # more as the transcript grows; 500 000 is far past a real session.
        self.DEFAULT_LLM_UI_TRANSCRIPT_MAX_CHARS: str = "500000"
        self.DEFAULT_LLM_UI_LOW_POWER_ENABLED: str = "off"
        self.DEFAULT_LLM_UI_FLUSH_INTERVAL: str = "500"
        self.DEFAULT_LLM_UI_MAX_BUFFER_SIZE: str = "2000"
        self.DEFAULT_LLM_UI_PASTE_MERGE_WINDOW: str = "100"
        self.DEFAULT_LLM_UI_SHOW_RUNTIME_TIMERS_ENABLED: str = "on"
        self.DEFAULT_LLM_UI_MOUSE_SUPPORT_ENABLED: str = "on"
        self.DEFAULT_LLM_UI_SYNCHRONIZED_OUTPUT_ENABLED: str = "on"
        super().__init__()

    LLM_UI_STATUS_INTERVAL = EnvField(
        int, doc="Interval in milliseconds for UI status checks."
    )

    LLM_UI_LONG_STATUS_INTERVAL = EnvField(
        int, doc="Interval in milliseconds for long-running UI status checks."
    )

    LLM_UI_LOW_POWER_ENABLED = EnvField(
        to_boolean,
        serialize=on_off,
        doc="Make the chat cheap to leave open on a slow machine or beside "
        "another busy terminal program. While on, a setting nothing else "
        "sets takes a low-cost value: {ENV_PREFIX}_LLM_UI_ACTIVE_REFRESH_INTERVAL "
        "1000, {ENV_PREFIX}_LLM_UI_MIN_REDRAW_INTERVAL 500, "
        "{ENV_PREFIX}_LLM_UI_TRANSCRIPT_MAX_CHARS 200000, "
        "{ENV_PREFIX}_LLM_SESSION_MESSAGE_POLL_INTERVAL 5000 and "
        "{ENV_PREFIX}_LLM_UI_MOUSE_SUPPORT_ENABLED off. A setting you set on "
        "its own still wins.",
    )

    LLM_UI_REFRESH_INTERVAL = EnvField(
        int, doc="Interval in milliseconds between idle repaints of the pane."
    )

    LLM_UI_ACTIVE_REFRESH_INTERVAL = EnvField(
        int,
        default_factory=lambda c: get_low_power_default(
            c, "LLM_UI_ACTIVE_REFRESH_INTERVAL"
        ),
        doc="Interval in milliseconds between repaints of the pane while a "
        "turn runs or a confirmation waits; it paces the working dots, one "
        "step per repaint. Never below 100. Idle repaints use "
        "{ENV_PREFIX}_LLM_UI_REFRESH_INTERVAL.",
    )

    LLM_UI_MIN_REDRAW_INTERVAL = EnvField(
        int,
        default_factory=lambda c: get_low_power_default(
            c, "LLM_UI_MIN_REDRAW_INTERVAL"
        ),
        doc="Shortest gap in milliseconds between two repaints caused by "
        "streamed output. Each repaint lays the whole screen out again, so a "
        "chunk-per-repaint stream keeps a core busy and floods the terminal "
        "(and tmux) with output. The default 300 (about 3 repaints a second) "
        "keeps a terminal shared with another program, such as a tmux pane "
        "beside Claude Code, responsive while a reply streams. Only the "
        "transcript waits: typing, the cursor and panels repaint at once.",
    )

    LLM_UI_TRANSCRIPT_MAX_CHARS = EnvField(
        int,
        default_factory=lambda c: get_low_power_default(
            c, "LLM_UI_TRANSCRIPT_MAX_CHARS"
        ),
        doc="Longest the transcript pane grows, in characters. Past it the "
        "oldest half is dropped from the pane (one line says so; /load reads "
        "the conversation again from history). Every streamed chunk re-sets "
        "the pane's text, so a smaller cap keeps each repaint cheaper. Never "
        "below 10000.",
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
        default_factory=lambda c: get_low_power_default(
            c, "LLM_UI_MOUSE_SUPPORT_ENABLED"
        ),
        doc="Let the full-screen chat read the mouse: wheel scrolling, clicks "
        "and drag selection inside its panes. Mouse reporting takes the mouse "
        "from the terminal (iTerm2, tmux), so its own scrolling and text "
        "selection stop working while zrb is open; turn it off to get them back.",
    )

    LLM_UI_SYNCHRONIZED_OUTPUT_ENABLED = EnvField(
        to_boolean,
        serialize=on_off,
        doc="Draw each frame of the full-screen chat in one piece "
        "(synchronized output, terminal mode 2026), so a terminal that shows "
        "two programs redrawing at once does not show half a frame. A "
        "terminal that does not know the mode ignores it; turn it off only if "
        "yours misbehaves.",
    )
