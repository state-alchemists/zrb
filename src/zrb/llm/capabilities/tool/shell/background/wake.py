"""Telling the session that started a background process that it ended."""

from zrb.config.config import CFG
from zrb.llm.capabilities.tool.shell.background.models import (
    BackgroundProcess,
    format_ending_words,
)
from zrb.llm.contracts.shared.input_source import BACKGROUND_INPUT

#: Characters of a caller-written description a wake-up names.
_WAKE_DESCRIPTION_CHARS = 80


def wake_session(handle: str, bp: BackgroundProcess, is_registered: bool) -> None:
    """Tell the session that started *bp* that it ended, once.

    The process ending is the only moment its result exists, and a session
    with nobody typing would otherwise not look until the next message. The
    message goes through the UI's own queue: a running turn reads it at its
    next model request, an idle session takes a turn of its own, and the
    UI's limit on consecutive wake-ups applies to it like any other.

    Skipped when the ending is already known to whoever would read it: the
    stop was asked for, the handle was consumed by a poll (*is_registered*
    false), or a `MonitorProcess(wait=...)` is blocked on it. It carries the
    handle and the exit code and never the output, which can hold a token and
    is the model's to read with `MonitorProcess`.
    """
    if not CFG.LLM_BACKGROUND_WAKE_ENABLED or bp.ui is None:
        return
    if bp.stop_requested or bp.waiters > 0 or not is_registered or bp.wake_sent:
        return
    bp.wake_sent = True
    message = (
        f"[Background process {handle} {format_ending_words(bp)}"
        f"{_describe_for_wake(bp)}. "
        f"MonitorProcess(handle='{handle}') reads its output.]"
    )
    try:
        bp.ui.input.submit_message(message, BACKGROUND_INPUT)
        bp.wake_message = message
    except (RuntimeError, OSError) as e:
        # A UI that is closing or a loop that is gone: the exit is still in
        # the next turn's live context, so this costs the nudge, not the result.
        CFG.LOGGER.debug(f"Could not wake the session for {handle}: {e}")


def withdraw_wake(bp: BackgroundProcess) -> None:
    """Take back the wake-up *bp* queued, if it is still waiting.

    Consuming the handle is the model reading the ending, so a wake-up still
    in the queue would start a turn about something already handled, and
    point it at a handle that no longer exists. One already delivered is
    beyond recall and is left alone.
    """
    if not bp.wake_message or bp.ui is None:
        return
    message, bp.wake_message = bp.wake_message, ""
    try:
        bp.ui.input.withdraw_message(message, BACKGROUND_INPUT)
    except (RuntimeError, OSError) as e:
        CFG.LOGGER.debug(f"Could not withdraw a wake-up: {e}")


def _describe_for_wake(bp: BackgroundProcess) -> str:
    """The description, only when the caller wrote it: without one it is the
    command line, which can carry a token, and this lands in the transcript."""
    if not (bp.description_given and bp.description):
        return ""
    return f": {bp.description.replace(chr(10), ' ')[:_WAKE_DESCRIPTION_CHARS]}"
