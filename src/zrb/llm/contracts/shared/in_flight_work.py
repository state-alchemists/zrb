"""In-flight background work queries, named without importing the tool layer.

Background tool registries register their liveness probes here when loaded.
Hooks such as `finish-nudge` query `has_in_flight_work()` without importing
`capabilities/tool`, keeping `capabilities/hook` and `capabilities/tool` acyclic.
"""

from __future__ import annotations

from collections.abc import Callable

_CHECKERS: dict[str, Callable[[], bool]] = {}


def register_in_flight_checker(name: str, check: Callable[[], bool]) -> None:
    """Register a liveness probe under *name* for the active session."""
    _CHECKERS[name] = check


def unregister_in_flight_checker(name: str) -> None:
    """Remove a registered liveness probe if present."""
    _CHECKERS.pop(name, None)


def has_in_flight_work() -> bool:
    """Whether any registered background-work source has live work in flight."""
    return any(check() for check in tuple(_CHECKERS.values()))
