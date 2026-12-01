"""The picker a plugin registers, so a choice can be asked on its own page.

`ui.picker` is a property of the UI serving a run, built on that UI's own
confirmation widget, so a process that renders the choice itself has no way to
answer it there. It registers an `AnyUIPicker` here instead, and
`capabilities/tool/ask.py` asks that one in place of the UI's.

With nothing registered, a choice goes to the UI's picker.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from zrb.llm.contracts.ui.any_ui_picker import AnyUIPicker

_page_picker: AnyUIPicker | None = None


def use_page_picker(picker: AnyUIPicker | None) -> None:
    """Ask choices with *picker* from now on; ``None`` puts the UI's own back."""
    global _page_picker
    _page_picker = picker


def get_page_picker() -> AnyUIPicker | None:
    """The registered page picker, or ``None`` when nothing registered one."""
    return _page_picker


def reset_page_picker() -> None:
    """Forget the registered picker, so a later ask finds none."""
    global _page_picker
    _page_picker = None
