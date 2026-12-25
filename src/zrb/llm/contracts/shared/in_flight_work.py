"""Work-state queries for hooks, named without importing the tool layer.

Tool modules register probes here when loaded, and hooks such as `finish-nudge`
ask without importing `capabilities/tool`, keeping `capabilities/hook` and
`capabilities/tool` acyclic. Three questions are answered:

- `has_in_flight_work()`: is anything still running?
- `list_unread_background_handles()`: which finished background commands has
  nobody read yet?
- `list_open_todos()`: which items of this session's todo list are not done?
"""

from __future__ import annotations

from collections.abc import Callable

_CHECKERS: dict[str, Callable[[], bool]] = {}
_UNREAD_HANDLE_PROBES: dict[str, Callable[[], list[str]]] = {}
_OPEN_TODO_PROBES: dict[str, Callable[[], list[str]]] = {}


def register_in_flight_checker(name: str, check: Callable[[], bool]) -> None:
    """Register a liveness probe under *name* for the active session."""
    _CHECKERS[name] = check


def unregister_in_flight_checker(name: str) -> None:
    """Remove a registered liveness probe if present."""
    _CHECKERS.pop(name, None)


def has_in_flight_work() -> bool:
    """Whether any registered background-work source has live work in flight."""
    return any(check() for check in tuple(_CHECKERS.values()))


def register_unread_handle_probe(name: str, probe: Callable[[], list[str]]) -> None:
    """Register under *name* a probe for finished background handles not yet read."""
    _UNREAD_HANDLE_PROBES[name] = probe


def list_unread_background_handles() -> list[str]:
    """Handles of finished background commands that nobody has read, any source."""
    return [h for probe in tuple(_UNREAD_HANDLE_PROBES.values()) for h in probe()]


def register_open_todo_probe(name: str, probe: Callable[[], list[str]]) -> None:
    """Register under *name* a probe for the session's todos not yet done."""
    _OPEN_TODO_PROBES[name] = probe


def list_open_todos() -> list[str]:
    """The text of the session's todos that are neither completed nor cancelled."""
    return [t for probe in tuple(_OPEN_TODO_PROBES.values()) for t in probe()]
