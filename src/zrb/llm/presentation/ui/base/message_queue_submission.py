"""The mechanics `submit_user_message_via_queue` is built from.

Admitting a source against the unattended-input limits, merging a pasted line
into the newest queued entry, and running a queued message as a turn.
"""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import replace
from datetime import datetime
from typing import TYPE_CHECKING, Any

from zrb.config.config import CFG
from zrb.llm.contracts.shared.ambient_state import input_provenance
from zrb.llm.contracts.shared.input_source import (
    BACKGROUND_INPUT,
    SESSION_INPUT,
    InputProvenance,
)
from zrb.llm.presentation.ui.any_ui import AnyUI
from zrb.llm.presentation.ui.base.user_echo import (
    AppendOutputFunc,
    echo_user_message,
    should_render_user_markdown,
)

if TYPE_CHECKING:
    from zrb.llm.presentation.ui.base.message_queue import MessageQueue, QueuedMessage


def is_source_admitted(
    queue: MessageQueue,
    source: InputProvenance | None,
    append_to_output: AppendOutputFunc,
) -> bool:
    """Count *source* against the unattended limits; False when it must wait."""
    if source == BACKGROUND_INPUT:
        return _is_background_wake_admitted(queue, append_to_output)
    if source == SESSION_INPUT:
        # Another session's message: not the user moving on either. The inbox
        # reader holds back the one over the limit, so it is counted, not cut.
        queue.unattended_session_messages += 1
        return True
    if source is not None:
        # The user's own words: the next wake-up has a fresh allowance.
        queue.unattended_wakes = 0
        queue.unattended_session_messages = 0
    _hush_speech()
    return True


def collect_attachments(attachment_sources: Sequence[AnyUI]) -> list[Any]:
    """Drain every source's pending attachments into one list."""
    attachments: list[Any] = []
    for source in attachment_sources:
        attachments.extend(source.input.take_pending_attachments())
    return attachments


def source_with_idle(
    source: InputProvenance | None, queue: MessageQueue
) -> InputProvenance | None:
    """*source* plus how long the chat was quiet before this submission.

    A turn's own words carry no time: without this a model reads a reply to a
    sentence it has just seen and a reply to one written an hour ago as the
    same act. The gap is only meaningful when nothing is running — a message
    sent during a turn measures from the *end of the turn before it*, which can
    be hours ago while the model has been working for seconds. Nothing is
    measured before the first turn of a session, and the source is left
    untouched then, so an untouched default still compares equal to
    `KEYBOARD_INPUT`.
    """
    if source is None or queue.turn_started_at is not None:
        return source
    if queue.last_turn_finished_at is None:
        return source
    return replace(source, idle_seconds=time.monotonic() - queue.last_turn_finished_at)


async def run_queued_message(
    stream_ai_response: Callable[[object, str, list], Awaitable[None]],
    llm_task: object,
    entry: QueuedMessage,
    queue: MessageQueue,
) -> None:
    """Stream *entry* as a turn, stamping the queue's turn clock around it."""
    token = input_provenance.set(entry.source)
    queue.turn_started_at = time.monotonic()
    try:
        await stream_ai_response(llm_task, entry.text, entry.attachments)
    finally:
        input_provenance.reset(token)
        queue.turn_started_at = None
        # The queue, not the module, holds this: two chat sessions in one
        # process must not read each other's silences.
        queue.last_turn_finished_at = time.monotonic()


def find_merge_candidate(queue: MessageQueue, now: datetime) -> QueuedMessage | None:
    """The newest queued entry, if it is an editable message inside the
    paste-burst window; a queued `/exec` job bounds the merge."""
    previous = queue.latest_editable()
    if previous is None or queue.peek_latest() is not previous:
        return None
    if not _is_paste_burst(previous, now, CFG.LLM_UI_PASTE_MERGE_WINDOW):
        return None
    return previous


def merge_paste_line(
    entry: QueuedMessage,
    *,
    text: str,
    attachments: list[Any],
    header: str,
    echo_targets: Sequence[AnyUI],
    append_markdown: Callable[[str], Any] | None,
) -> None:
    """Append one paste line to `entry` and reflect it on every echo target."""
    combined = f"{entry.text}\n{text}"
    entry.text = combined
    entry.attachments += attachments
    # Selects the fallback for a target that cannot splice its echo.
    rendered = append_markdown is not None and should_render_user_markdown(combined)
    for target in echo_targets:
        _reflect_merged(target, entry, header, text, rendered=rendered)
    # Refresh after redrawing so slow Markdown rendering does not expire the
    # merge window before the next pasted line arrives.
    entry.submitted_at = datetime.now()
    # A line just typed is as young as a fresh submission: the grace restarts.
    entry.queued_at = time.monotonic()


def _is_background_wake_admitted(
    queue: MessageQueue, append_to_output: AppendOutputFunc
) -> bool:
    # Not the user moving on: nothing here cuts the voice, and a wake-up
    # that would be one too many is left to the next turn's live context,
    # which still lists the command as exited.
    limit = CFG.LLM_BACKGROUND_WAKE_MAX_CONSECUTIVE
    if 0 < limit <= queue.unattended_wakes:
        append_to_output(
            f"\n[{limit} background wake-ups in a row with no message from "
            "you: this one waits for your next message.]\n"
        )
        return False
    queue.unattended_wakes += 1
    return True


def _hush_speech() -> None:
    """Quiet what this session is saying, if anything, and drop what it queued.

    Imported here rather than at module level: the queue is shared by every UI
    and by their tests, while the speech stack drags in the hook manager, the
    prompt and the speech backends. `interrupt_speech` is a no-op when the
    session has nothing speaking, so a UI with speech off pays only the import.
    """
    # lazy: zrb internal (heavy via transitive)
    from zrb.llm.presentation.speech.feature import interrupt_speech

    interrupt_speech()


def _is_paste_burst(
    previous: QueuedMessage | None, now: datetime, window_ms: int
) -> bool:
    """Whether `previous` arrived within `window_ms` (non-positive disables)."""
    if previous is None or previous.submitted_at is None:
        return False
    if window_ms <= 0:
        return False
    return (now - previous.submitted_at).total_seconds() * 1000 <= window_ms


def _reflect_merged(
    target: AnyUI, entry: QueuedMessage, header: str, body: str, *, rendered: bool
) -> None:
    """Draw a merged paste line on one target.

    A target that cannot splice gets the line through its own output path,
    verbatim when the combined message is Markdown (rendering a fragment is
    meaningless).
    """
    try:
        if target.display.redraw_echo(entry) is not None:
            return
    except Exception as e:
        CFG.LOGGER.debug(f"Child UI echo redraw failed: {e}")
    try:
        if rendered:
            target.append_to_output(f"{header}{body}\n")
        else:
            _echo_to_target(target, header, body)
    except Exception as e:
        CFG.LOGGER.debug(f"Child UI merged-echo fallback failed: {e}")


def _echo_to_target(target: AnyUI, header: str, body: str) -> None:
    """Write an ordinary user echo to this target only, never a broadcast,
    so a child that already redrew in place gets no duplicate."""
    echo_user_message(
        target.append_to_output,
        target.display.append_markdown,
        header=header,
        body=body,
    )
