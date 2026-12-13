"""Reading a session switch a UI carries on its tools role."""

from __future__ import annotations


def get_session_switch(ui: object, name: str) -> bool | None:
    """The switch *name* on a UI's tools role, or None when it never set one.

    `getattr` plus the ``isinstance`` filter rather than a plain attribute
    read: a headless UI need not carry the tools role, and a stand-in's
    auto-created attribute is a mock, not a decision.
    """
    value = getattr(getattr(ui, "tools", None), name, None)
    return value if isinstance(value, bool) else None
