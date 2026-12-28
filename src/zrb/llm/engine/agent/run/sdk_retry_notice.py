"""Show the retries a provider SDK makes on its own.

The OpenAI and Anthropic SDKs retry a request that timed out or failed (twice by
default) before pydantic-ai sees an error, and say so only in their loggers. A
run whose provider answered 408 and then hung on the retry showed "working" and
nothing else. `watch_sdk_retries` reads those loggers while a model request is
made and draws one line per retry with the run's print function.

The SDK loggers are read through a filter, which runs for every record a logger
makes before any handler sees it. The filter lowers nothing for anyone else: it
passes on only the records the logger would have passed before it was
installed. The run is found through a context variable, set in the task that
makes the request, so a sub-agent's retry is drawn by the sub-agent.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from contextlib import AbstractContextManager
from contextvars import ContextVar
from dataclasses import dataclass

from zrb.util.contextvar_scope import scoped

# The level each SDK logger is read at. OpenAI logs the failure reason at DEBUG
# with cheap arguments. Anthropic, at DEBUG, dumps every request's options --
# the whole history -- so it is read at INFO, where only the retry line is.
_SDK_LOGGER_LEVELS = {
    "openai._base_client": logging.DEBUG,
    "anthropic._base_client": logging.INFO,
}
# The records that name why an attempt failed; the retry line comes after them.
_STATUS_MESSAGE = "Encountered an HTTP status error: %i"
_EXCEPTION_MESSAGE = "Encountered exception: %s"
_RETRY_PREFIX = "Retrying request"


@dataclass
class _RetryWatch:
    """One request's print function and the reason its last attempt failed."""

    print_fn: Callable[..., object]
    reason: str = ""


_current_watch: ContextVar[_RetryWatch | None] = ContextVar(
    "zrb_sdk_retry_watch", default=None
)


class _SdkRetryReader:
    """Reads an SDK logger's records for the current request's watch.

    `should_pass_on` is the logger's filter. It is installed with the logger
    lowered to the level it is read at, and passes a record on only when the
    logger would have passed it at its own level from before.
    """

    def __init__(self, logger: logging.Logger, own_level: int) -> None:
        self._logger = logger
        self._own_level = own_level

    def should_pass_on(self, record: logging.LogRecord) -> bool:
        watch = _current_watch.get()
        if watch is not None:
            read_sdk_record(watch, record)
        return record.levelno >= self._threshold()

    def _threshold(self) -> int:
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
    if record.msg == _EXCEPTION_MESSAGE and args:
        watch.reason = str(args[0])
        return
    if not (isinstance(record.msg, str) and record.msg.startswith(_RETRY_PREFIX)):
        return
    watch.print_fn(create_retry_notice(watch.reason, args))
    watch.reason = ""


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


_installed = False


def install_sdk_retry_filters() -> None:
    """Put the filter on each SDK logger, once per process."""
    global _installed
    if _installed:
        return
    _installed = True
    for name, level in _SDK_LOGGER_LEVELS.items():
        logger = logging.getLogger(name)
        logger.addFilter(_SdkRetryReader(logger, logger.level).should_pass_on)
        if logger.getEffectiveLevel() > level:
            logger.setLevel(level)


def watch_sdk_retries(
    print_fn: Callable[..., object],
) -> AbstractContextManager[None]:
    """Draw the SDK's retries of the requests made inside this block."""
    install_sdk_retry_filters()
    return scoped(_current_watch, _RetryWatch(print_fn))
