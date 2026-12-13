"""The interface a session-state sink implements.

A sink writes one snapshot, reads it back by session name, and lists past
sessions filtered by task path and start time. Where the bytes go is the
implementation's; the snapshot's shape is `SessionStateLog`'s."""

import datetime
from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from zrb.session_state_log.session_state_log import (
        SessionStateLog,
        SessionStateLogList,
    )


class AnySessionStateLogger(ABC):
    @abstractmethod
    def write(self, session_log: "SessionStateLog"):
        pass

    @abstractmethod
    def read(self, session_name: str) -> "SessionStateLog":
        pass

    @abstractmethod
    def list(
        self,
        task_path: list[str],
        min_start_time: datetime.datetime,
        max_start_time: datetime.datetime,
        page: int = 0,
        limit: int = 10,
    ) -> "SessionStateLogList":
        pass
