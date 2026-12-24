"""A state sink that keeps each session as a JSON file in one directory.

It owns the directory, the retention window, and the pruning that runs at most
once per interval, and it writes through a temporary file so a reader never sees
half a snapshot. Serializing is the model's job, not this one's."""

import datetime
import hashlib
import os
import stat
import tempfile
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from zrb.context.any_context import zrb_print
from zrb.session_state_logger.any_session_state_logger import AnySessionStateLogger
from zrb.util.file import delete_file_quietly, read_file, write_file

if TYPE_CHECKING:
    from zrb.session_state_log.session_state_log import (
        SessionStateLog,
        SessionStateLogList,
    )

_StartedSessions = list[tuple[datetime.datetime, "SessionStateLog"]]

#: The longest an unchanged snapshot may go untouched before its file's mtime is
#: refreshed. Retention pruning reads that mtime, so a live but idle session
#: must keep it current — far above 10 Hz, and cut to half the retention window
#: when that is shorter (see `FileSessionStateLogger.heartbeat_seconds`).
HEARTBEAT_SECONDS = 60.0

#: How many sessions one logger remembers; the oldest is forgotten first, and a
#: forgotten session is simply written again on its next snapshot.
REMEMBERED_SESSIONS = 64

#: Touched when a directory is pruned; its age says when that last happened.
_PRUNE_MARKER = ".last-pruned"


class FileSessionStateLogger(AnySessionStateLogger):
    def __init__(
        self,
        session_log_dir: str | Callable[[], str],
        retention_seconds: int | Callable[[], int] = 0,
        prune_interval_seconds: int | Callable[[], int] = 86400,
    ):
        """Persist session logs as JSON files under *session_log_dir*.

        Logs older than *retention_seconds* (0 keeps all) are pruned on a
        process's first write to a directory, at most once per
        *prune_interval_seconds*.
        """
        self.session_log_dir_param = session_log_dir
        self._retention_seconds = retention_seconds
        self._prune_interval_seconds = prune_interval_seconds
        self._pruned_dirs: set[str] = set()
        # The memory that lets `write` skip an unchanged snapshot, bounded to
        # `REMEMBERED_SESSIONS` so a long-lived server does not grow with every
        # session it has ever logged.
        self._written: OrderedDict[str, "_Written"] = OrderedDict()

    def get_session_log_dir(self) -> str:
        """The session log directory, calling `session_log_dir` if callable.

        ``~`` is expanded here, once, so every path this logger builds agrees:
        the JSON file, its atomic temp file, the timeline entry, listing and
        pruning. Expanding only in the writer would leave ``list`` and pruning
        looking at a literal ``~`` directory while the log landed in the home
        directory.
        """
        if callable(self.session_log_dir_param):
            directory = self.session_log_dir_param()
        else:
            directory = self.session_log_dir_param
        return os.path.expanduser(directory)

    def write(self, session_log: "SessionStateLog"):
        """Persist *session_log*, touching the disk only when it changed.

        A chat session writes its state ten times a second for as long as it is
        open, and an idle one produces the same snapshot every time. Swapping a
        byte-identical file in 600 times a minute is filesystem churn — inode
        and journal writes that watchers and indexers react to — for a result
        nobody can tell apart. The snapshot is serialized every time, because
        that is how a change is seen; it is written only when it differs from
        the last one this logger wrote and the file is still there. An
        unchanged snapshot still refreshes the file's mtime every
        `HEARTBEAT_SECONDS`, because retention pruning reads it and an idle
        session is a live one.
        """
        session_log_dir = self.get_session_log_dir()
        if session_log_dir not in self._pruned_dirs:
            self._pruned_dirs.add(session_log_dir)
            self._delete_expired(session_log_dir, keep=session_log.name)
        session_file_path = self.get_session_file_path(session_log.name)
        written = self._write_session_file(
            session_file_path, session_log.model_dump_json()
        )
        if session_log.start_time != "":
            self._ensure_timeline_entry(session_log, written)

    def heartbeat_seconds(self) -> float:
        """How long an unchanged snapshot may go untouched: `HEARTBEAT_SECONDS`,
        or half the retention window when that is shorter, so a file is always
        refreshed well before pruning would call it expired."""
        try:
            retention = _resolve(self._retention_seconds)
        except ValueError:
            return HEARTBEAT_SECONDS  # unreadable: `_get_prune_window` reports it
        if retention <= 0:
            return HEARTBEAT_SECONDS
        return min(HEARTBEAT_SECONDS, retention / 2)

    def read(self, session_name: str) -> "SessionStateLog":
        session_file_path = self.get_session_file_path(session_name)
        return _state_log_models().SessionStateLog.model_validate_json(
            read_file(session_file_path)
        )

    def list(
        self,
        task_path: list[str],
        min_start_time: datetime.datetime,
        max_start_time: datetime.datetime,
        page: int = 0,
        limit: int = 10,
    ) -> "SessionStateLogList":
        timeline_dir = os.path.join(self.get_session_log_dir(), "_timeline", *task_path)
        if not os.path.exists(timeline_dir):
            return _state_log_models().SessionStateLogList(total=0, data=[])
        matching_sessions = self._find_sessions_started_between(
            timeline_dir, min_start_time, max_start_time
        )
        matching_sessions.sort(key=lambda x: x[0], reverse=True)
        start_index = page * limit
        paginated_sessions = matching_sessions[start_index : start_index + limit]
        return _state_log_models().SessionStateLogList(
            total=len(matching_sessions),
            data=[session_log for _, session_log in paginated_sessions],
        )

    def get_session_file_path(self, session_name: str) -> str:
        return os.path.join(self.get_session_log_dir(), f"{session_name}.json")

    def _find_sessions_started_between(
        self,
        timeline_dir: str,
        min_start_time: datetime.datetime,
        max_start_time: datetime.datetime,
    ) -> _StartedSessions:
        matching_sessions: _StartedSessions = []
        for _, _, files in os.walk(timeline_dir):
            for file_name in files:
                session_name = os.path.splitext(file_name)[0]
                try:
                    session_log = self.read(session_name)
                    start_time = self._get_start_time(session_log)
                except (OSError, ValueError):
                    # Pruned meanwhile by this process or another, caught
                    # mid-write, or corrupt. `ValueError` covers pydantic's
                    # `ValidationError`. One unreadable entry must not turn the
                    # whole listing into a 500.
                    continue
                if min_start_time <= start_time <= max_start_time:
                    matching_sessions.append((start_time, session_log))
        return matching_sessions

    def _ensure_timeline_entry(
        self, session_log: "SessionStateLog", written: "_Written"
    ) -> None:
        timeline_dir_path = self._get_timeline_dir_path(session_log)
        timeline_path = os.path.join(timeline_dir_path, session_log.name)
        if written.is_timeline_made and os.path.exists(timeline_path):
            return
        write_file(timeline_path, "")
        written.is_timeline_made = True

    def _delete_expired(self, session_log_dir: str, keep: str) -> None:
        """Delete expired logs and their timeline entries, except *keep*.

        A timeline entry whose log is gone is removed too, since listing would
        fail on it. Errors are swallowed so pruning never breaks the write: a
        duration the window cannot read is reported and skipped, never raised at
        the write. Rate-limited per directory by `_PRUNE_MARKER`, since each
        `zrb` command is its own process.
        """
        seconds, interval = self._get_prune_window()
        if seconds <= 0 or not _should_prune_now(session_log_dir, interval):
            return
        cutoff = time.time() - seconds
        self._prune_timeline_entries(session_log_dir, keep, cutoff)
        try:
            entries = list(os.scandir(session_log_dir))
        except OSError:
            return
        for entry in entries:
            name, extension = os.path.splitext(entry.name)
            if (
                extension == ".json"
                and name != keep
                and _is_expired(entry.path, cutoff)
            ):
                delete_file_quietly(entry.path)

    def _prune_timeline_entries(
        self, session_log_dir: str, keep: str, cutoff: float
    ) -> None:
        timeline_dir = os.path.join(session_log_dir, "_timeline")
        for dir_path, _, file_names in os.walk(timeline_dir, topdown=False):
            for file_name in file_names:
                log_path = os.path.join(session_log_dir, f"{file_name}.json")
                if file_name != keep and _is_expired(log_path, cutoff):
                    delete_file_quietly(os.path.join(dir_path, file_name))
            if dir_path != timeline_dir:
                try:
                    os.rmdir(dir_path)
                except OSError:
                    pass

    def _get_prune_window(self) -> tuple[int, int]:
        """The retention and prune interval in seconds.

        `(0, 0)` when either setting cannot be read, which prunes nothing: the
        refusal is reported here, because pruning must not fail the write that
        triggered it.
        """
        try:
            return (
                _resolve(self._retention_seconds),
                _resolve(self._prune_interval_seconds),
            )
        except ValueError as e:
            zrb_print(f"Error: Skipping session-log retention: {e}", plain=True)
            return (0, 0)

    def _write_session_file(self, session_file_path: str, content: str) -> "_Written":
        digest = hashlib.blake2b(content.encode("utf-8"), digest_size=16).digest()
        now = time.monotonic()
        written = self._written.get(session_file_path)
        if (
            written is not None
            and written.digest == digest
            and _is_regular_file(session_file_path)
        ):
            self._written.move_to_end(session_file_path)
            if now - written.touched_at >= self.heartbeat_seconds():
                try:
                    os.utime(session_file_path)
                except OSError:
                    pass  # pruned between the check and the touch
                written.touched_at = now
            return written
        session_dir_path = os.path.dirname(session_file_path)
        if not os.path.isdir(session_dir_path):
            os.makedirs(session_dir_path, exist_ok=True)
        _write_json_atomically(session_file_path, content)
        is_timeline_made = written.is_timeline_made if written else False
        written = _Written(digest, now, is_timeline_made)
        self._written[session_file_path] = written
        self._written.move_to_end(session_file_path)
        while len(self._written) > REMEMBERED_SESSIONS:
            self._written.popitem(last=False)
        return written

    def _get_timeline_dir_path(self, session_log: "SessionStateLog") -> str:
        start_time = self._get_start_time(session_log)
        time_parts = [
            start_time.year,
            start_time.month,
            start_time.day,
            start_time.hour,
            start_time.minute,
            start_time.second,
        ]
        return os.path.join(
            self.get_session_log_dir(),
            "_timeline",
            *session_log.path,
            *(str(part) for part in time_parts),
        )

    def _get_start_time(self, session_log: "SessionStateLog") -> datetime.datetime:
        return datetime.datetime.strptime(
            session_log.start_time, "%Y-%m-%d %H:%M:%S.%f"
        )


@dataclass
class _Written:
    """What a logger knows of one session file it wrote: a digest of the
    content (not the content), when the file was last touched, and whether the
    timeline entry is made."""

    digest: bytes
    touched_at: float
    is_timeline_made: bool = False


def _resolve(value: int | Callable[[], int]) -> int:
    return value() if callable(value) else value


def _should_prune_now(session_log_dir: str, interval: int) -> bool:
    """Whether *session_log_dir* is due a prune — its last one more than
    *interval* seconds ago — marking it done if so."""
    marker = os.path.join(session_log_dir, _PRUNE_MARKER)
    try:
        if time.time() - os.path.getmtime(marker) < interval:
            return False
    except OSError:
        pass  # never pruned
    try:
        os.makedirs(session_log_dir, exist_ok=True)
        with open(marker, "ab"):
            pass
        os.utime(marker)
    except OSError:
        return False
    return True


def _is_regular_file(path: str) -> bool:
    """Whether *path* is a regular file, not a symlink or anything else.

    A path the logger wrote is a regular file; if it is anything now, skipping
    the write would keep following whatever replaced it, where the atomic swap
    replaces the entry itself.
    """
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)
    except OSError:
        return False


def _is_expired(path: str, cutoff: float) -> bool:
    """Whether *path* was last written before *cutoff*, or is gone."""
    try:
        return os.path.getmtime(path) < cutoff
    except OSError:
        return True


def _write_json_atomically(file_path: str, content: str) -> None:
    """Replace *file_path* with *content* without exposing a partial file.

    The web UI polls these logs, so a reader must see either the previous log
    or the finished one. The content goes to a unique temp file beside the
    target and `os.replace` swaps it in; a crashed write leaves a temp file,
    never a broken log.
    """
    dir_path = os.path.dirname(file_path)
    descriptor, temp_path = tempfile.mkstemp(
        dir=dir_path, prefix=f".{os.path.basename(file_path)}.", suffix=".tmp"
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as f:
            f.write(content)
        os.replace(temp_path, file_path)
    except BaseException:
        delete_file_quietly(temp_path)
        raise


def _state_log_models():
    # lazy: transitively heavy -- session_state_log declares pydantic models.
    from zrb.session_state_log import session_state_log

    return session_state_log
