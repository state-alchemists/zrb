"""What the session-state commands share: whose state they are reading, and when.

`/usage`, `/goal` and `/todo` answer questions about *this conversation*, and all
three read the session from the UI rather than from the ambient tool session: a
slash command runs outside a turn, where the ambient ContextVar still holds
whatever the last turn left there.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from zrb.llm.presentation.ui.any_ui import AnyUI

# A stored timestamp is `datetime.now().isoformat()[:19]` with the `T` swapped:
# long enough to place a change in a day, short enough to sit in a panel row.
_STAMP_WIDTH = 19


def get_ui_session_name(ui: "AnyUI | None") -> str:
    """The session *ui* is showing, or ``""`` when there is no UI.

    Empty is a real answer, not a failure: a headless run records no session
    name, and the caller decides what a command means without one.
    """
    if ui is None:
        return ""
    return ui.session.conversation_session_name or ""


def format_stamp(value: str) -> str:
    """A stored timestamp as a person reads it, or ``"not recorded"``.

    The stores write `datetime.now().isoformat()`, which is already local time —
    so nothing here converts it, and a second conversion would move it twice.
    Seconds are kept because a goal and a todo list can change within a minute
    of each other, and the two panels are read side by side.
    """
    text = (value or "").strip()
    if not text:
        return "not recorded"
    return text.replace("T", " ")[:_STAMP_WIDTH]
