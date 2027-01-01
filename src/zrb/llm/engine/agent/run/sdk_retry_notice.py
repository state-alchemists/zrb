"""Show the retries a provider SDK makes on its own.

The OpenAI and Anthropic SDKs retry a request that timed out or failed (twice by
default) before pydantic-ai sees an error, and say so only in their loggers. A
run whose provider answered 408 and then hung on the retry showed "working" and
nothing else. `watch_sdk_retries` reads those loggers while a model request is
made and draws one line per retry with the run's print function.

The SDK loggers are read through a filter, which runs for every record a logger
makes before any handler sees it. A logger is lowered to the level it is read
at only while a request is being watched, and put back when the last watched
request ends; meanwhile the filter passes on only the records the logger would
have passed at its own level. The run is found through a context variable, set
in the task that makes the request, so a sub-agent's retry is drawn by the
sub-agent.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass

# The level each SDK logger is read at. OpenAI logs the failure reason at DEBUG
# with cheap arguments. Anthropic, at DEBUG, dumps every request's options --
# the whole history -- so it is read at INFO, where only the retry line is.
_SDK_LOGGER_LEVELS = {
    "openai._base_client": logging.DEBUG,
    "anthropic._base_client": logging.INFO,
}
# The records that name why an attempt failed all start "Encountered", with the
# reason as their argument ("Encountered exception: %s", in some versions
# "Encountered a timeout exception: %s"); the retry line comes after them.
_STATUS_MESSAGE = "Encountered an HTTP status error: %i"
_REASON_PREFIX = "Encountered"
_RETRY_PREFIX = "Retrying request"


@dataclass
class _RetryWatch:
    """One request's print function and the reason its last attempt failed.

    ``active`` is what makes the watch safe to hold across a yielded stream: the
    block that opened it may end in a different ``contextvars.Context`` than the
    one it started in, and a context variable cannot be reset across contexts. A
    finished watch marks itself done instead, and every context that still holds
    it ignores it.
    """

    print_fn: Callable[..., object]
    reason: str = ""
    active: bool = True


_current_watch: ContextVar[_RetryWatch | None] = ContextVar(
    "zrb_sdk_retry_watch", default=None
)


class _SdkLoggerLease:
    """One SDK logger, lowered while at least one request is watched.

    `should_pass_on` is the logger's filter. Outside a watch the logger keeps
    its own level and every record passes. During one it passes a record only
    when the logger would have passed it at the level it had before.
    """

    def __init__(self, name: str, read_level: int) -> None:
        self._logger = logging.getLogger(name)
        self._read_level = read_level
        self._lock = threading.RLock()
        self._holders = 0
        self._own_level = logging.NOTSET
        self._logger.addFilter(self.should_pass_on)

    def acquire(self) -> None:
        with self._lock:
            if self._holders == 0:
                self._own_level = self._logger.level
                if self._logger.getEffectiveLevel() > self._read_level:
                    self._logger.setLevel(self._read_level)
            self._holders += 1

    def release(self) -> None:
        with self._lock:
            if self._holders <= 0:
                return
            self._holders -= 1
            # Put back only a level this lease set: one configured meanwhile stays.
            if self._holders == 0 and self._logger.level == self._read_level:
                self._logger.setLevel(self._own_level)

    def should_pass_on(self, record: logging.LogRecord) -> bool:
        watch = _current_watch.get()
        # A watch finished in another context could not reset this one's token.
        # It marked itself done instead, and every context ignores it from there,
        # so a stale reference can never attribute a later retry to a closed run.
        if watch is not None and watch.active:
            read_sdk_record(watch, record)
        with self._lock:
            if self._holders == 0:
                return True
            return record.levelno >= self._threshold()

    def _threshold(self) -> int:
        with self._lock:
            if self._own_level != logging.NOTSET:
                return self._own_level
            parent = self._logger.parent
            return parent.getEffectiveLevel() if parent is not None else logging.WARNING


def read_sdk_record(watch: _RetryWatch, record: logging.LogRecord) -> None:
    """Note a failure reason, or draw the retry line the SDK just logged."""
    args = record.args if isinstance(record.args, tuple) else ()
    if record.msg == _STATUS_MESSAGE and args:
        watch.reason = f"HTTP {args[0]}"
        return
    if not isinstance(record.msg, str):
        return
    if record.msg.startswith(_REASON_PREFIX) and args:
        watch.reason = str(args[0])
        return
    if not record.msg.startswith(_RETRY_PREFIX):
        return
    notice = create_retry_notice(watch.reason, args)
    watch.reason = ""
    try:
        watch.print_fn(notice)
    except Exception:
        # Never let a closed UI or stream abort the provider SDK's retry loop.
        pass


def create_retry_notice(reason: str, args: tuple[object, ...]) -> str:
    """The line for one SDK retry: why, how long until it, and which one it is.

    The SDKs log the delay as the first float among the arguments and, in the
    newer OpenAI SDK, the retry number and the most there will be after it; a
    format that lacks one leaves it out of the line.
    """
    delay = next((arg for arg in args if isinstance(arg, float)), None)
    counts = [arg for arg in args if isinstance(arg, int) and not isinstance(arg, bool)]
    failed = (
        f"Provider request failed ({reason})" if reason else "Provider request failed"
    )
    # A backoff is often under a second, which ":.0f" would draw as 0s.
    precision = ".1f" if delay is not None and delay < 10 else ".0f"
    wait = f" in {delay:{precision}}s" if delay is not None else ""
    which = f" (retry {counts[0]} of {counts[1]})" if len(counts) >= 2 else ""
    return f"\n[SYSTEM] {failed}, the provider SDK retries{wait}{which}..."


_leases: list[_SdkLoggerLease] = []
_leases_lock = threading.Lock()


def _get_leases() -> list[_SdkLoggerLease]:
    """The lease of each SDK logger, made on the first watched request."""
    with _leases_lock:
        if not _leases:
            _leases.extend(
                _SdkLoggerLease(name, level)
                for name, level in _SDK_LOGGER_LEVELS.items()
            )
        return list(_leases)


@contextmanager
def watch_sdk_retries(print_fn: Callable[..., object]) -> Iterator[None]:
    """Draw the SDK's retries of the requests made inside this block."""
    leases = _get_leases()
    for lease in leases:
        lease.acquire()
    watch = _RetryWatch(print_fn)
    token = _current_watch.set(watch)
    try:
        yield
    finally:
        # The block may end in another context than it started in — a stream
        # closed from elsewhere cannot reset this one's token. Marking the watch
        # done is what any context can do; the reference left behind is inert.
        watch.active = False
        with suppress(ValueError):
            _current_watch.reset(token)
        for lease in leases:
            lease.release()
