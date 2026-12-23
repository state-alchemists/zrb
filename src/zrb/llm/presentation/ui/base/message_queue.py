"""Message queue shared by every chat UI.

Every submission lands here — a message typed mid-turn included — and the
message loop runs one entry at a time. A queued message is handed to the
running turn as soon as that turn reaches a safe checkpoint (the start of its
next model request), so an instruction given mid-turn is read without waiting
for the turn to end; an entry the user is editing, and one younger than
`EARLY_DELIVERY_GRACE_SECONDS`, is left until the next checkpoint so Up Arrow
can still catch it (ADR-0076). `Ctrl+G` (`send_queued_messages_now`)
skips both waits, for a user who wants the words in now.

Entries are mutable and `run` reads `entry.text` at execution time, so
editing a queued message is a field write. Anything still in the queue has not
started running.
"""

from __future__ import annotations

import asyncio
import time
from collections import deque
from collections.abc import Awaitable, Callable, Coroutine, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import TYPE_CHECKING, Any

from zrb.config.config import CFG
from zrb.llm.contracts.shared.ambient_state import input_provenance
from zrb.llm.contracts.shared.input_source import (
    BACKGROUND_INPUT,
    KEYBOARD_INPUT,
    SESSION_INPUT,
    InputProvenance,
    is_unattended_input,
)
from zrb.llm.presentation.ui.any_ui import AnyUI
from zrb.llm.presentation.ui.base.user_echo import (
    AppendOutputFunc,
    echo_user_message,
    should_render_user_markdown,
)

if TYPE_CHECKING:
    from zrb.llm.contracts.types import UserContent


EARLY_DELIVERY_GRACE_SECONDS = 1.0
"""How long a queued message is kept before a checkpoint may deliver it.

A submission reaches the running turn at its next safe checkpoint, which can
be a fraction of a second after Enter. Without a pause nothing could be taken
back — Up Arrow would have to be pressed before the user finished letting go
of the key — so a message waits this long first, and `Ctrl+G` skips the wait
for a user who means it now.
"""


@dataclass
class EchoSpan:
    """Where one UI's echo of a message landed in that UI's output buffer.

    `text` lets a redraw verify the span still holds the line before splicing.
    """

    start: int
    end: int
    text: str


class QueuedMessage:
    """A user message (or exec job) waiting in the queue.

    `run` must read `text` and `attachments` at execution time so edits made
    while queued are picked up.
    """

    def __init__(
        self,
        *,
        text: str,
        attachments: list["UserContent"],
        kind: str,
        run: Callable[[], Coroutine[Any, Any, None]],
        source: InputProvenance | None = None,
    ):
        self.text = text
        self.attachments = attachments
        self.kind = kind  # "message" | "exec" | "compact"
        self.run = run
        self.source = source
        # For paste-burst merging; None (e.g. `/exec` jobs) never merges.
        self.submitted_at: datetime | None = None
        # `time.monotonic()` at submission, refreshed when a paste merges into
        # this entry: early delivery waits out `EARLY_DELIVERY_GRACE_SECONDS`.
        self.queued_at: float = 0.0
        # True while the user holds this entry in the input field (Up Arrow).
        # A checkpoint leaves it be, so an edit is never cut short by delivery.
        self.is_being_edited: bool = False
        # Kept so an edit can rebuild the echoed line in the same style.
        self.echo_marker: str = ""
        self.echo_timestamp: str = ""
        # Set when Ctrl+G hands the entry to the live run; None while it waits.
        self.delivered_at: datetime | None = None
        # Keyed by target UI: a `MultiUI` echoes into every child.
        self.echo_spans: dict[Any, EchoSpan] = {}

    @property
    def is_editable(self) -> bool:
        """Whether this entry is a user message (as opposed to an `/exec` job)."""
        return self.kind == "message"


class MessageQueue(asyncio.Queue):
    """An `asyncio.Queue` of `QueuedMessage` entries with peek/remove access."""

    def __init__(self, maxsize: int = 0):
        super().__init__(maxsize)
        # Declared for the type checker; asyncio.Queue's stubs omit them.
        self._queue: deque[QueuedMessage] = deque()
        self._finished: asyncio.Event
        self._putters: deque[asyncio.Future[None]] = deque()
        self._wakeup_next: Callable[[deque[asyncio.Future[None]]], None]
        # When the last turn finished (monotonic), read at the next submission
        # to say how long the chat was quiet; see `_source_with_idle`.
        self.last_turn_finished_at: float | None = None
        # Set while a queued turn runs. A submission that arrives during one has
        # no silence to report: the model has just seen this conversation.
        self.turn_started_at: float | None = None
        # The `last_turn_finished_at` a quiet-chat compaction was offered for:
        # one offer per quiet spell, renewed only by another turn finishing.
        self.idle_compaction_offered_for: float | None = None
        # Background-process wake-ups queued since the user last wrote. A turn
        # a wake-up starts can start another command, which wakes it again; this
        # is what `submit_user_message_via_queue` counts to stop that loop.
        self.unattended_wakes: int = 0
        # Messages from other sessions queued since the user last wrote; the
        # inbox reader leaves the next one waiting once this reaches
        # `LLM_SESSION_MESSAGE_MAX_CONSECUTIVE`, so two sessions cannot answer
        # each other forever.
        self.unattended_session_messages: int = 0
        # Signals `get_ready` when an entry arrives without popping it early.
        self._has_items = asyncio.Event()

    async def get_ready(self) -> QueuedMessage:
        """Pop the oldest entry once any active paste-merge window settles.

        An idle message loop calling `get()` pops the opening line of a
        multi-line unbracketed paste on the next event-loop tick — before
        trailing lines arrive from stdin — defeating `LLM_UI_PASTE_MERGE_WINDOW`.
        Waiting out the remaining window while the head is still the newest
        editable keyboard entry lets trailing lines merge into it first.
        """
        while True:
            while not self._queue:
                self._has_items.clear()
                await self._has_items.wait()
            delay = self._get_paste_settle_delay(self._queue[0])
            if delay <= 0:
                return self.get_nowait()
            await asyncio.sleep(delay)

    async def get_ready_or_idle(
        self, create_idle_job: Callable[[], QueuedMessage]
    ) -> QueuedMessage:
        """`get_ready`, or the job *create_idle_job* builds once the chat is quiet.

        A chat that has sat quiet for `LLM_IDLE_COMPACTION_DELAY_MINUTES` since
        its last turn is offered one compaction before the provider's cache
        lapses. The job is put on this queue rather than run beside it, so it
        is a job like any other: it never overlaps a turn, and a message typed
        meanwhile waits behind it. One offer per quiet spell, and none before
        the first turn: a history loaded from disk has no request in this
        process to fork, so its summary would read it at full price.
        """
        while True:
            wait = self._idle_compaction_wait()
            if wait is None:
                return await self.get_ready()
            try:
                return await asyncio.wait_for(self.get_ready(), wait)
            except TimeoutError:
                self.idle_compaction_offered_for = self.last_turn_finished_at
                if not self._queue:
                    self.put_nowait(create_idle_job())

    def _idle_compaction_wait(self) -> float | None:
        """Seconds until this chat is due its quiet-spell compaction, or None
        when it is not due one at all."""
        delay_minutes = CFG.LLM_IDLE_COMPACTION_DELAY_MINUTES
        finished = self.last_turn_finished_at
        if delay_minutes <= 0 or finished is None:
            return None
        if finished == self.idle_compaction_offered_for:
            return None
        return max(0.0, finished + delay_minutes * 60 - time.monotonic())

    async def wait_for_an_item(self) -> None:
        """Return once at least one entry is queued; takes nothing off the queue.

        The event is set on insert and cleared only when the queue empties, so a
        queue that already holds something returns at once. A blocked
        `MonitorProcess(wait)` watches this: the user's words are the reason to
        stop waiting, and reading them stays the turn's business at its next
        model request.
        """
        await self._has_items.wait()

    def peek_latest(self) -> "QueuedMessage | None":
        """The newest not-yet-started entry, or None."""
        return self._queue[-1] if self._queue else None

    def pending(self) -> "tuple[QueuedMessage, ...]":
        """Every not-yet-started entry, oldest first."""
        return tuple(self._queue)

    def latest_editable(self) -> "QueuedMessage | None":
        """The newest not-yet-started user message (skips `/exec` jobs)."""
        for entry in reversed(self._queue):
            if entry.is_editable:
                return entry
        return None

    def editable_before(self, entry: QueuedMessage) -> "QueuedMessage | None":
        """The user message queued before `entry`, or None (also when `entry`
        is no longer queued)."""
        items = list(self._queue)
        try:
            index = items.index(entry)
        except ValueError:
            return None
        for older in reversed(items[:index]):
            if older.is_editable:
                return older
        return None

    def editable_after(self, entry: QueuedMessage) -> "QueuedMessage | None":
        """The user message queued after `entry` (newer), or None."""
        items = list(self._queue)
        try:
            index = items.index(entry)
        except ValueError:
            return None
        for newer in items[index + 1 :]:
            if newer.is_editable:
                return newer
        return None

    def find_pending(
        self, text: str, source: "InputProvenance | None"
    ) -> "QueuedMessage | None":
        """The oldest not-yet-started message with *text* from *source*'s channel.

        The channel, not the whole source: a queued entry's source also carries
        how long the chat was quiet when it arrived, which the sender never knew.
        """
        channel = source.channel if source is not None else None
        for entry in self._queue:
            entry_channel = entry.source.channel if entry.source is not None else None
            if entry.text == text and entry_channel == channel:
                return entry
        return None

    def contains(self, entry: QueuedMessage) -> bool:
        """Whether `entry` is still queued (not yet consumed by `get()`)."""
        return entry in self._queue

    def deliverable(
        self,
        now: float,
        grace: float = EARLY_DELIVERY_GRACE_SECONDS,
        immediate_entry: QueuedMessage | None = None,
    ) -> "tuple[QueuedMessage, ...]":
        """Entries safe to hand to a live run, oldest first.

        Hold an entry being edited, and give other recent entries their grace.
        A hands-free utterance may skip only its own grace; it cannot send a
        different draft before the user finishes editing it.

        A held entry is not a barrier: it stays in the queue, and the entries
        after it still go. Stopping the scan at an edit would let an open draft
        stall the turn indefinitely — and speech, having no `Ctrl+G` behind it,
        would then never arrive. A queued `/exec` is a barrier, because later
        messages must wait for the command itself.
        """
        ready: list[QueuedMessage] = []
        for entry in self._queue:
            if not entry.is_editable:
                break
            if not entry.is_being_edited and (
                entry is immediate_entry or now - entry.queued_at >= grace
            ):
                ready.append(entry)
        return tuple(ready)

    def remove(self, entry: QueuedMessage) -> None:
        """Remove `entry` from the queue without running it.

        Keeps `join()` and blocked `put()` callers working: the entry never
        reaches `task_done`, and the freed slot wakes the next producer.
        """
        self._queue.remove(entry)
        if not self._queue:
            self._has_items.clear()
        self._unfinished_tasks -= 1
        if self._unfinished_tasks == 0:
            self._finished.set()
        self._wakeup_next(self._putters)

    def _put(self, item: QueuedMessage) -> None:
        super()._put(item)
        self._has_items.set()

    def _get(self) -> QueuedMessage:
        item = super()._get()
        if not self._queue:
            self._has_items.clear()
        return item

    def _get_paste_settle_delay(self, entry: QueuedMessage) -> float:
        """Seconds left before *entry* is past the paste-merge window."""
        window_ms = CFG.LLM_UI_PASTE_MERGE_WINDOW
        if window_ms <= 0 or not entry.is_editable or entry.submitted_at is None:
            return 0.0
        if entry.source is None or entry.source.channel != KEYBOARD_INPUT.channel:
            return 0.0
        # Only the newest entry can absorb a paste burst (`_merge_candidate`).
        if self._queue[-1] is not entry:
            return 0.0
        elapsed_ms = (datetime.now() - entry.submitted_at).total_seconds() * 1000
        return max(0.0, (window_ms - elapsed_ms) / 1000)


def submit_user_message_via_queue(
    *,
    append_to_output: AppendOutputFunc,
    stream_ai_response: Callable[[object, str, list], Awaitable[None]],
    queue: MessageQueue,
    attachment_sources: Sequence[AnyUI],
    echo_targets: Sequence[AnyUI],
    llm_task: Any,
    user_message: str,
    marker: str,
    append_markdown: Callable[[str], Any] | None = None,
    source: InputProvenance | None = KEYBOARD_INPUT,
) -> None:
    """Shared mechanics behind `BaseUI.submit_user_message` and
    `MultiUI.submit_user_message`: echo, collect attachments, then queue a
    `QueuedMessage`.

    Every submission is queued, whether or not a turn is running. A message
    typed mid-turn therefore waits where the user can see it, edit it
    (Up/Enter), delete it (Ctrl+X) or send it into the live run on demand
    (Ctrl+G, `send_queued_messages_now`); Up Arrow means the same whatever
    run context happens to be registered.

    A standalone UI passes `[self]` as `attachment_sources` and `echo_targets`;
    a `MultiUI` passes its children.

    A terminal without bracketed paste submits a paste one line per Enter; a
    line arriving within `CFG.LLM_UI_PASTE_MERGE_WINDOW` of the newest queued
    entry is appended to it.

    The voice stops first. A reply still being read aloud describes a turn the
    user has just moved past, so a reply that arrives as text *and* as voice
    cannot outlive the text being answered: what is queued is dropped and the
    sentence in flight is cut. It is the hush a barge-in does from the
    microphone, reached from the keyboard too; the turn itself is untouched.
    """
    if source == BACKGROUND_INPUT:
        # Not the user moving on: nothing here cuts the voice, and a wake-up
        # that would be one too many is left to the next turn's live context,
        # which still lists the command as exited.
        limit = CFG.LLM_BACKGROUND_WAKE_MAX_CONSECUTIVE
        if 0 < limit <= queue.unattended_wakes:
            append_to_output(
                f"\n[{limit} background wake-ups in a row with no message from "
                "you: this one waits for your next message.]\n"
            )
            return
        queue.unattended_wakes += 1
    elif source == SESSION_INPUT:
        # Another session's message: not the user moving on either. The inbox
        # reader holds back the one over the limit, so it is counted, not cut.
        queue.unattended_session_messages += 1
    else:
        if source is not None:
            # The user's own words: the next wake-up has a fresh allowance.
            queue.unattended_wakes = 0
            queue.unattended_session_messages = 0
        _hush_speech()
    now = datetime.now()
    timestamp = now.strftime("%H:%M")
    header = f"\n{marker} {timestamp} >> "

    def emit_echo() -> str:
        return echo_user_message(
            append_to_output,
            append_markdown,
            header=header,
            body=user_message.strip(),
        )

    # A non-keyboard source is a distinct input channel; never combine it with
    # an adjacent keyboard burst whose provenance would otherwise win.
    previous = _merge_candidate(queue, now) if source == KEYBOARD_INPUT else None
    if previous is None:
        echo = emit_echo()
        # Files the user staged with `/attach` belong to the user's next
        # message: a wake-up or a peer's message arriving first leaves them.
        attachments = (
            []
            if is_unattended_input(source)
            else _collect_attachments(attachment_sources)
        )
        entry = QueuedMessage(
            text=user_message,
            attachments=attachments,
            kind="message",
            run=lambda: _run_queued_message(stream_ai_response, llm_task, entry, queue),
            source=_source_with_idle(source, queue),
        )
        entry.echo_marker = marker
        entry.echo_timestamp = timestamp
        if echo:
            for target in echo_targets:
                target.display.track_echo_span(entry, echo)
        else:
            # A Markdown body was rendered, so nothing landed verbatim; a target
            # that can track a rendered echo (the default UI) is handed the
            # header and recovers the span from the block the renderer wrote.
            for target in echo_targets:
                target.display.track_rendered_echo(entry, header)
        # Stamp after echoing so slow Markdown rendering does not consume the
        # paste-merge window before the next pasted line arrives.
        entry.submitted_at = datetime.now()
        entry.queued_at = time.monotonic()
        queue.put_nowait(entry)
        return

    # A merged line's only visible trace is the per-target reflection, so
    # echo it here if collecting attachments fails.
    try:
        attachments = _collect_attachments(attachment_sources)
    except Exception:
        emit_echo()
        raise
    _merge_into(
        previous,
        text=user_message,
        attachments=attachments,
        header=header,
        echo_targets=echo_targets,
        append_markdown=append_markdown,
    )


def raise_if_cancelling() -> None:
    """Raise `CancelledError` when the running task has a cancel pending.

    A task cancelled while it awaits another passes the cancel on and sees no
    exception if that one absorbs it and returns, so a loop checks this after
    each job instead of taking the next one."""
    current = asyncio.current_task()
    if current is not None and current.cancelling() > 0:
        raise asyncio.CancelledError()


async def settle_previous_job(job: "asyncio.Task[object] | None") -> None:
    """Await a still-running previous job, swallowing its outcome."""
    if job is None or job.done():
        return
    try:
        await job
    except (KeyboardInterrupt, SystemExit):
        # Process-level interrupts are not a job outcome.
        raise
    except BaseException:
        # A cancel aimed at the awaiting loop must still propagate.
        current = asyncio.current_task()
        if current is not None and current.cancelling() > 0:
            raise


async def _run_queued_message(
    stream_ai_response: Callable[[object, str, list], Awaitable[None]],
    llm_task: object,
    entry: QueuedMessage,
    queue: "MessageQueue",
) -> None:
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


def _source_with_idle(
    source: InputProvenance | None, queue: "MessageQueue"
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


def _merge_candidate(queue: MessageQueue, now: datetime) -> "QueuedMessage | None":
    """The newest queued entry, if it is an editable message inside the
    paste-burst window; a queued `/exec` job bounds the merge."""
    previous = queue.latest_editable()
    if previous is None or queue.peek_latest() is not previous:
        return None
    if not _is_paste_burst(previous, now, CFG.LLM_UI_PASTE_MERGE_WINDOW):
        return None
    return previous


def _merge_into(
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


def _collect_attachments(attachment_sources: Sequence[AnyUI]) -> list[Any]:
    """Drain every source's pending attachments into one list."""
    attachments: list[Any] = []
    for source in attachment_sources:
        attachments.extend(source.input.take_pending_attachments())
    return attachments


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
            _emit_echo_verbatim_to(target, header, body)
        else:
            _emit_echo_to(target, header, body)
    except Exception as e:
        CFG.LOGGER.debug(f"Child UI merged-echo fallback failed: {e}")


def _emit_echo_to(target: AnyUI, header: str, body: str) -> None:
    """Write an ordinary user echo to this target only, never a broadcast,
    so a child that already redrew in place gets no duplicate."""
    echo_user_message(
        target.append_to_output,
        target.display.append_markdown,
        header=header,
        body=body,
    )


def _emit_echo_verbatim_to(target: AnyUI, header: str, body: str) -> None:
    """Write one target's merged paste line verbatim, never rendered."""
    target.append_to_output(f"{header}{body}\n")


def _is_paste_burst(
    previous: "QueuedMessage | None", now: datetime, window_ms: int
) -> bool:
    """Whether `previous` arrived within `window_ms` (non-positive disables)."""
    if previous is None or previous.submitted_at is None:
        return False
    if window_ms <= 0:
        return False
    return (now - previous.submitted_at).total_seconds() * 1000 <= window_ms
