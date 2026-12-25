"""When the turn's answer was written, and when the screen first showed it.

`append_answer` runs on the turn's own task and only marks the output buffer;
the text reaches the terminal when prompt_toolkit next repaints, on a pass of
its own. Two debug lines — one at each end — are what tell a late answer from a
late screen: one when the answer is appended, one when the screen paints, so a
screen that stayed unpainted for long says the process never reached its
render pass.

The probe costs one comparison per render and one line per answer, so it is
left in place rather than switched on: at `WARNING` — the default level —
nothing is written at all.

One record, one screen: this is a module singleton, so two terminals rendering
in one process share the record and the second one's paint goes unreported.
Keying it by UI would not repair that — a `MultiUI` runs the turn with its own
fan-out object while each target renders its own status bar, so the two call
sites would never name the same key and the probe would go silent. Single-screen
`zrb chat` is what it measures.
"""

from __future__ import annotations

import threading
import time
from typing import Callable

from zrb.config.config import CFG

# Seconds the screen may go unpainted before the gap is worth a line. The
# default UI repaints on its own loop — every `LLM_UI_ACTIVE_REFRESH_INTERVAL`
# while a turn runs, every `LLM_UI_REFRESH_INTERVAL` when the screen is still —
# so a longer gap is the process not getting to its render pass, not a still
# screen.
_STALL_SECONDS = 5.0


class PaintTiming:
    """The last answer written, and the render passes that followed it.

    Append runs on the turn's task and paint on the UI's loop, so the two
    touch the state under a lock; the clock is injected so a test can decide
    what "later" means without sleeping.
    """

    def __init__(
        self,
        clock: Callable[[], float] = time.monotonic,
        stall_seconds: float = _STALL_SECONDS,
    ) -> None:
        self._clock = clock
        self._stall_seconds = stall_seconds
        self._lock = threading.Lock()
        self._appended_at: float | None = None
        self._last_paint: float | None = None

    def note_answer_appended(self, chars: int) -> None:
        """Record that the turn's answer was written down: *chars* of markdown."""
        with self._lock:
            self._appended_at = self._clock()
        CFG.LOGGER.debug(f"Answer appended: {chars} characters")

    def note_screen_painted(self) -> None:
        """Record a render pass: the screen has just caught up with the buffer.

        Called from a control prompt_toolkit evaluates on every render, so it
        says nothing unless an answer is waiting for its first paint, or the
        screen missed a repaint it should have had.
        """
        now = self._clock()
        with self._lock:
            waited = None if self._appended_at is None else now - self._appended_at
            gap = None if self._last_paint is None else now - self._last_paint
            self._appended_at = None
            self._last_paint = now
        if waited is not None:
            CFG.LOGGER.debug(f"Answer painted: {waited:.3f}s after the append")
        if gap is not None and gap >= self._stall_seconds:
            CFG.LOGGER.debug(f"The screen went {gap:.1f}s without painting")


paint_timing = PaintTiming()
