"""The interactive session runner, at L0.

A chat session is driven two ways. One-shot (`run_non_interactive_session` in
`task/chat/running.py`) needs no UI at all — it reads the UIs already attached
and runs the inner task once. Interactive builds a UI from the task's own
values, replays the stored conversation onto it, runs its loop and reads its
display back: that is presentation work, so it lives in
`zrb.llm.presentation.ui.session`, and the task asks this module for it instead of
importing `ui/`.

`presentation/ui/fallback/interactive_runner.py` registers the runner, as a
stand-in that loads the session UI when a session starts, and
`task/chat/running.py` imports it, so every chat task has one. If something
cleared it, a task asked to run interactively has no way to present itself, and
says so rather than going quiet.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from typing import TypeAlias

    #: Takes the chat task, then the session's own arguments as keywords.
    InteractiveRunner: TypeAlias = Callable[..., Awaitable[object]]

_runner: "InteractiveRunner | None" = None


def register_interactive_runner(runner: "InteractiveRunner") -> None:
    """Make *runner* what an interactive session is driven by from now on."""
    global _runner
    _runner = runner


def register_default_interactive_runner(runner: "InteractiveRunner") -> None:
    """Make *runner* the session runner, unless one is registered already.

    For a module that fills the seam when it loads. Which loads first is not
    something an application controls, so the default must never replace a runner
    it chose; `register_interactive_runner` after it still does.
    """
    global _runner
    if _runner is None:
        _runner = runner


def get_interactive_runner() -> "InteractiveRunner | None":
    """The registered runner, or ``None`` when nothing registered one."""
    return _runner


def clear_interactive_runner() -> None:
    """Forget the registered runner, so a later ask finds none."""
    global _runner
    _runner = None
