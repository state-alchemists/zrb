"""The picker a plugin registers, so a choice can be asked on its own page.

`ui.picker` is a property of the UI serving a run, built on that UI's own
confirmation widget, so a process that renders the choice itself has no way to
answer it there. It registers an `AnyUIPicker` here instead, and
`capabilities/tool/ask.py` asks that one in place of the UI's.

Two registrations, because a page and a run are not the same size. A process
with one page registers once and every run in it is that page's — the usual
shape, and what `use_page_picker` does. A process with a page per run scopes it
with `page_picker`, so a question from one run cannot be rendered and answered
by another run's page: the process-wide slot is one, and whichever page
registered last would otherwise be the one asked.

With nothing registered, a choice goes to the UI's picker.
"""

from __future__ import annotations

import contextlib
from contextvars import ContextVar
from typing import TYPE_CHECKING, Iterator

if TYPE_CHECKING:
    from zrb.llm.contracts.ui.any_ui_picker import AnyUIPicker

_page_picker: AnyUIPicker | None = None
# The picker belonging to the run this context serves. It outranks the
# process-wide one and goes away with the context that set it.
_scoped_picker: ContextVar["AnyUIPicker | None"] = ContextVar(
    "scoped_page_picker", default=None
)


def use_page_picker(picker: "AnyUIPicker | None") -> None:
    """Ask every run in this process with *picker*; ``None`` puts the UI's own back."""
    global _page_picker
    _page_picker = picker


@contextlib.contextmanager
def page_picker(picker: "AnyUIPicker") -> Iterator[None]:
    """Ask this run's choices with *picker*, and the enclosing one's after it.

    For a process whose pages belong to runs rather than to the process: entering
    leaves every other run asking whoever it asked before, and leaving the block
    gives this one back.
    """
    token = _scoped_picker.set(picker)
    try:
        yield
    finally:
        _scoped_picker.reset(token)


def get_page_picker() -> "AnyUIPicker | None":
    """The picker registered for this run, else the process-wide one, else none."""
    return _scoped_picker.get() or _page_picker


def reset_page_picker() -> None:
    """Forget both registrations, so a later ask finds none."""
    global _page_picker
    _page_picker = None
    _scoped_picker.set(None)
