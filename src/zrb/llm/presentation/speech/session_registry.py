"""The live speech sessions of each chat session, for the controls that reach
them from outside: dictation silences the one a user talks over."""

from __future__ import annotations

import logging
import weakref
from collections.abc import Callable
from typing import Generic, TypeVar

from zrb.llm.contracts.shared.feature_config import current_session_key

logger = logging.getLogger(__name__)

_Session = TypeVar("_Session")


class SessionRegistry(Generic[_Session]):
    """Sessions held weakly, by the key of the chat session they speak for."""

    def __init__(self) -> None:
        self._by_key: "dict[str, weakref.WeakSet[_Session]]" = {}

    def add(self, key: str, session: _Session) -> None:
        self._by_key.setdefault(key, weakref.WeakSet()).add(session)

    def discard(self, key: str, session: _Session) -> None:
        sessions = self._by_key.get(key)
        if sessions is None:
            return
        sessions.discard(session)
        if not sessions:
            self._by_key.pop(key, None)

    def for_each(self, key: str | None, act: Callable[[_Session], None]) -> None:
        """Run *act* on each session of *key* (default: the current chat
        session), logging a failure instead of stopping at it."""
        resolved_key = current_session_key() if key is None else key
        for session in list(self._by_key.get(resolved_key, ())):
            try:
                act(session)
            except Exception as exc:
                logger.warning(f"Speech control failed: {exc}")
