"""How often the default UI repaints on its own while a turn is running.

One owner for the interval, because two things read it: the refresh loop waits
this long between repaints, and the working dots take one step per interval.
The dots follow the clock rather than the number of repaints, so a keystroke or
a streamed chunk cannot change the status bar, and the animation runs at the
same speed whatever else repaints the screen.
"""

from __future__ import annotations

import time

from zrb.config.config import CFG

# The least the loop waits, whatever the setting, so a mistyped zero cannot spin
# it.
_MIN_ACTIVE_REPAINT_SECONDS = 0.1


def active_repaint_seconds() -> float:
    """Wait between repaints while a turn runs or a confirmation is open.

    Read per call, so a changed `LLM_UI_ACTIVE_REFRESH_INTERVAL` applies to the
    next wait.
    """
    return max(_MIN_ACTIVE_REPAINT_SECONDS, CFG.LLM_UI_ACTIVE_REFRESH_INTERVAL / 1000)


def working_dots() -> str:
    """Three characters of "." and spaces: one more dot per active interval,
    from none to three and round again, read off the monotonic clock."""
    dots = int(time.monotonic() / active_repaint_seconds()) % 4
    return "." * dots + " " * (3 - dots)
