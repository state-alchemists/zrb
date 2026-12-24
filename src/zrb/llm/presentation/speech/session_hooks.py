"""The hooks a speech session adds to each `HookManager`."""

from __future__ import annotations

import weakref
from typing import TYPE_CHECKING, Any

from zrb.llm.capabilities.hook.contracts.types import HookEvent

if TYPE_CHECKING:
    from zrb.llm.capabilities.hook.manager import HookManager

HookBinding = tuple[Any, "list[HookEvent]"]


class SessionHooks:
    """Remembers what a session added to each manager, so it can be taken back.

    The bound methods are kept because `remove_hook` matches on identity, and a
    bound method is a new object on every attribute read.
    """

    def __init__(self) -> None:
        self._by_manager: (
            "weakref.WeakKeyDictionary[HookManager, list[HookBinding]]"
        ) = weakref.WeakKeyDictionary()

    def replace(self, manager: "HookManager", bindings: list[HookBinding]) -> None:
        """Make *bindings* the session's hooks on *manager*, whatever it added
        before. A manager re-applied on each run would otherwise speak every
        reply twice."""
        self.remove(manager)
        for hook, events in bindings:
            _add_hook(manager, hook, events)
        self._by_manager[manager] = bindings

    def remove(self, manager: "HookManager") -> None:
        for hook, _ in self._by_manager.pop(manager, []):
            manager.remove_hook(hook)

    def remove_all(self) -> None:
        for manager in list(self._by_manager):
            self.remove(manager)


def _add_hook(manager: "HookManager", hook: Any, events: "list[HookEvent]") -> None:
    # The Stop hook goes first: it only queues a line, while what can follow it
    # is a judge that answers late, after the reply is already on screen. At
    # equal priority the list is the run order, so the ear waits for nothing.
    if HookEvent.STOP in events:
        manager.add_hook(hook, events=events, index=0)
    else:
        manager.add_hook(hook, events=events)
