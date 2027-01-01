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
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any

from zrb.config.config import CFG
from zrb.llm.contracts.shared.input_source import (
    KEYBOARD_INPUT,
    InputProvenance,
    is_unattended_input,
)
from zrb.llm.presentation.ui.any_ui import AnyUI
from zrb.llm.presentation.ui.base.message_queue_submission import (
    collect_attachments,
    find_merge_candidate,
    is_source_admitted,
    merge_paste_line,
    run_queued_message,
    source_with_idle,
)
from zrb.llm.presentation.ui.base.user_echo import AppendOutputFunc, echo_user_message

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

#: How often a wait for a ready entry looks again while the user edits one.
_EDIT_RECHECK_SECONDS = 0.1
#: The shortest pause between two looks, so a rounding error cannot spin.
_MIN_RECHECK_SECONDS = 0.01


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
        # Signals `wait_for_a_ready_item` whenever the queue mutates (put/get/remove),
        # so an `/exec` barrier suspends without periodic polling.
        self._changed = asyncio.Event()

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

    async def wait_for_an_item(self) -> None:
        """Return once at least one entry is queued; takes nothing off the queue.

        The event is set on insert and cleared only when the queue empties, so a
        queue that already holds something returns at once. A blocked
        `MonitorProcess(wait)` watches this: the user's words are the reason to
        stop waiting, and reading them stays the turn's business at its next
        model request.
        """
        await self._has_items.wait()

    async def wait_for_a_ready_item(
        self, grace: float = EARLY_DELIVERY_GRACE_SECONDS
    ) -> None:
        """Return once the next checkpoint would hand an entry to the turn.

        A wait that ends on Enter ends inside the entry's grace window, so the
        model request that follows goes out without it: the tool result says
        the user wrote, and the words arrive one request later. This waits out
        the grace, and an entry being edited, before it returns. An `/exec` job
        never ends it: no checkpoint delivers one, so a wait that stopped for it
        would tell the model the user wrote when nobody did, and stop again on
        every retry. The job runs when the turn ends; a message queued behind it
        waits with it.
        """
        while True:
            await self.wait_for_an_item()
            now = time.monotonic()
            if len(self.deliverable(now, grace)) > 0:
                return
            delay = self._read_seconds_until_ready(now, grace)
            self._changed.clear()
            if delay is None:
                await self._changed.wait()
                continue
            try:
                await asyncio.wait_for(self._changed.wait(), timeout=delay)
            except TimeoutError:
                pass

    def _read_seconds_until_ready(self, now: float, grace: float) -> float | None:
        """Seconds until the first entry `deliverable` could take leaves its grace,
        or ``None`` when blocked by a non-editable barrier (e.g. ``/exec``).

        The scan stops where `deliverable` stops, at an `/exec` job: nothing
        before it can become ready with time alone, so returning ``None`` lets
        the waiter block on queue mutation instead of polling. An entry being
        edited has no end the queue can observe directly, so the wait re-checks
        after `_EDIT_RECHECK_SECONDS`.
        """
        has_editable = False
        has_edited = False
        waits: list[float] = []
        for entry in self._queue:
            if not entry.is_editable:
                break
            has_editable = True
            if entry.is_being_edited:
                has_edited = True
            else:
                waits.append(entry.queued_at + grace - now)
        if not has_editable:
            return None
        if not waits:
            return _EDIT_RECHECK_SECONDS
        delay = min(waits)
        if has_edited:
            delay = min(delay, _EDIT_RECHECK_SECONDS)
        return max(delay, _MIN_RECHECK_SECONDS)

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
        self._changed.set()
        self._unfinished_tasks -= 1
        if self._unfinished_tasks == 0:
            self._finished.set()
        self._wakeup_next(self._putters)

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

    def _put(self, item: QueuedMessage) -> None:
        super()._put(item)
        self._has_items.set()
        self._changed.set()

    def _get(self) -> QueuedMessage:
        item = super()._get()
        if not self._queue:
            self._has_items.clear()
        self._changed.set()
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
    if not is_source_admitted(queue, source, append_to_output):
        return
    now = datetime.now()
    submission = _Submission(
        append_to_output=append_to_output,
        append_markdown=append_markdown,
        stream_ai_response=stream_ai_response,
        queue=queue,
        attachment_sources=attachment_sources,
        echo_targets=echo_targets,
        llm_task=llm_task,
        user_message=user_message,
        marker=marker,
        source=source,
        timestamp=now.strftime("%H:%M"),
    )
    # A non-keyboard source is a distinct input channel; never combine it with
    # an adjacent keyboard burst whose provenance would otherwise win.
    previous = find_merge_candidate(queue, now) if source == KEYBOARD_INPUT else None
    if previous is None:
        submission.enqueue()
    else:
        submission.merge_into(previous)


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


@dataclass(frozen=True)
class _Submission:
    """One `submit_user_message_via_queue` call: how it is echoed and queued."""

    append_to_output: AppendOutputFunc
    append_markdown: Callable[[str], Any] | None
    stream_ai_response: Callable[[object, str, list], Awaitable[None]]
    queue: MessageQueue
    attachment_sources: Sequence[AnyUI]
    echo_targets: Sequence[AnyUI]
    llm_task: Any
    user_message: str
    marker: str
    source: InputProvenance | None
    timestamp: str

    @property
    def header(self) -> str:
        return f"\n{self.marker} {self.timestamp} >> "

    def enqueue(self) -> None:
        """Echo the message and queue it as a new entry."""
        echo = self._echo()
        # Files the user staged with `/attach` belong to the user's next
        # message: a wake-up or a peer's message arriving first leaves them.
        attachments = (
            []
            if is_unattended_input(self.source)
            else collect_attachments(self.attachment_sources)
        )
        entry = QueuedMessage(
            text=self.user_message,
            attachments=attachments,
            kind="message",
            run=lambda: run_queued_message(
                self.stream_ai_response, self.llm_task, entry, self.queue
            ),
            source=source_with_idle(self.source, self.queue),
        )
        entry.echo_marker = self.marker
        entry.echo_timestamp = self.timestamp
        self._track_echo(entry, echo)
        # Stamp after echoing so slow Markdown rendering does not consume the
        # paste-merge window before the next pasted line arrives.
        entry.submitted_at = datetime.now()
        entry.queued_at = time.monotonic()
        self.queue.put_nowait(entry)

    def merge_into(self, previous: QueuedMessage) -> None:
        """Append this message to *previous* as one more pasted line."""
        # A merged line's only visible trace is the per-target reflection, so
        # echo it here if collecting attachments fails.
        try:
            attachments = collect_attachments(self.attachment_sources)
        except Exception:
            self._echo()
            raise
        merge_paste_line(
            previous,
            text=self.user_message,
            attachments=attachments,
            header=self.header,
            echo_targets=self.echo_targets,
            append_markdown=self.append_markdown,
        )

    def _echo(self) -> str:
        return echo_user_message(
            self.append_to_output,
            self.append_markdown,
            header=self.header,
            body=self.user_message.strip(),
        )

    def _track_echo(self, entry: QueuedMessage, echo: str) -> None:
        if echo:
            for target in self.echo_targets:
                target.display.track_echo_span(entry, echo)
            return
        # A Markdown body was rendered, so nothing landed verbatim; a target
        # that can track a rendered echo (the default UI) is handed the
        # header and recovers the span from the block the renderer wrote.
        for target in self.echo_targets:
            target.display.track_rendered_echo(entry, self.header)
