"""Browser tool config: the agent's own Playwright session and its profile."""

from __future__ import annotations

from zrb.config.env_field import EnvField, on_off
from zrb.util.string.conversion import to_boolean


class LLMBrowserMixin:
    ENV_PREFIX: str

    def __init__(self):
        self.DEFAULT_LLM_BROWSER_ENABLED: str = "off"
        self.DEFAULT_LLM_BROWSER_HEADLESS: str = "off"
        self.DEFAULT_LLM_BROWSER_PROFILE_DIR: str = "~/.zrb/browser-profile"
        super().__init__()

    LLM_BROWSER_ENABLED = EnvField(
        to_boolean,
        serialize=on_off,
        doc=(
            "Give the agent the browser tools (`BrowserNavigate`, "
            "`BrowserSnapshot`, `BrowserClick`, `BrowserType`, "
            "`BrowserScreenshot`). Off by default: a browser is a window on the "
            "screen, and it can type into whatever page it is pointed at. The "
            "switch is the whole namespace -- with it off, no browser is ever "
            "launched. Default: off."
        ),
    )

    LLM_BROWSER_HEADLESS = EnvField(
        to_boolean,
        serialize=on_off,
        doc=(
            "Run the agent's own browser without a window. Off shows it, so a "
            "person can watch what the agent is doing on their screen. Default: "
            "off."
        ),
    )

    LLM_BROWSER_PROFILE_DIR = EnvField(
        str,
        doc=(
            "Where the agent's own browser keeps its profile: cookies, logins "
            "and the local storage of every site it has visited. A persistent "
            "directory is what lets those logins survive a restart, so point it "
            "at a profile you have signed in to once and the agent reuses that "
            "session. `~` is expanded. Default: `~/.zrb/browser-profile`."
        ),
    )
