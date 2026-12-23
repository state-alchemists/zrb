"""The message lifecycle of a `BaseUI`: queue it, run it, deliver it early.

Every message enters one queue — typed, spoken, or reported by a background
command — and leaves it one of three ways: the message loop runs it as the next
turn, `send_queued_messages_now` hands it to the live run, or the user edits or
deletes it while it is still pending. `BaseUI` keeps the names its contract
declares (`AnyUIInput`); what happens between submission and the turn lives
here.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, cast

from zrb.config.config import CFG
from zrb.llm.contracts.shared.input_source import (
    KEYBOARD_INPUT,
    is_unattended_input,
)
from zrb.llm.presentation.ui.base.message_queue import (
    MessageQueue,
    QueuedMessage,
    raise_if_cancelling,
    settle_previous_job,
    submit_user_message_via_queue,
)
from zrb.llm.presentation.ui.base.queue_delivery import (
    DeliveryReport,
    send_queued_messages_now,
)
from zrb.llm.presentation.ui.fallback.echo_broadcast import broadcast_echo
from zrb.llm.presentation.ui.idle_compaction import create_idle_compaction_job
from zrb.task.any_task import AnyTask

if TYPE_CHECKING:
    from zrb.llm.contracts.shared.input_source import InputProvenance
    from zrb.llm.orchestration.task.llm_task import LLMTask
    from zrb.llm.presentation.ui.base.ui import BaseUI

logger = logging.getLogger(__name__)


class BaseUIMessaging:
    """Queue submissions, run them one at a time, and deliver them early.

    The queue and the loop that drains it belong to the session, so the owner
    exposes this part's `submit_message`/`submit_user_message` and the
    `AnyUIInput` delivery names; a backend override on the host still wins.
    """

    def __init__(self, base_ui: "BaseUI") -> None:
        self._base_ui = base_ui
        self._queue: MessageQueue = MessageQueue()

    @property
    def message_queue(self) -> MessageQueue:
        """The queue this session's submissions land on."""
        return self._queue

    @property
    def effective_message_queue(self) -> MessageQueue:
        """The queue submissions land on: the `MultiUI` parent's, else own."""
        parent = self._base_ui.multi_ui_parent
        if parent is not None:
            return parent.message_queue
        return self._base_ui.message_queue

    @property
    def queued_message_count(self) -> int:
        """Messages waiting for the current turn to finish."""
        return self.effective_message_queue.qsize()

    def send_queued_messages_now(
        self,
        may_interrupt: bool = True,
        only_ready: bool = False,
        immediate_entry: QueuedMessage | None = None,
        move_shell: bool | None = None,
    ) -> DeliveryReport:
        """Ask the owning UI to deliver queued messages; see `queue_delivery`."""
        owner = self._base_ui
        parent = owner.multi_ui_parent
        if parent is not None:
            return parent.input.send_queued_messages_now(
                may_interrupt=may_interrupt,
                only_ready=only_ready,
                immediate_entry=immediate_entry,
                move_shell=move_shell,
            )
        report = send_queued_messages_now(
            active_run_context=owner.active_run_context,
            queue=self.effective_message_queue,
            is_turn_running=owner.is_turn_running,
            is_waiting_for_answer=owner.is_waiting_for_answer,
            cancel_turn=lambda: owner.cancel_current_turn("send_now"),
            may_interrupt=may_interrupt,
            only_ready=only_ready,
            immediate_entry=immediate_entry,
            cut_signal=owner.shell_cut_signal,
            move_shell=move_shell,
        )
        owner.redraw_echoes(report.delivered_entries)
        return report

    def deliver_queued_messages_early(self) -> DeliveryReport:
        """Hand the ready queued messages to the running turn at a checkpoint.

        Called by the run loop as it builds its next model request, so a
        message typed mid-turn is read within that turn instead of after it.
        Only the entries the queue calls ready go — not one being edited, and
        none inside its grace window — and nothing is interrupted (ADR-0076).
        """
        return self._base_ui.send_queued_messages_now(
            may_interrupt=False, only_ready=True
        )

    def delete_queued_message(self, entry: QueuedMessage) -> None:
        """Drop a still-queued message and remove its echo from every UI.

        No-op when its turn already started.
        """
        queue = self.effective_message_queue
        if not queue.contains(entry):
            return
        queue.remove(entry)
        broadcast_echo(self._base_ui, lambda ui: ui.display.remove_echo(entry))

    async def process_messages_loop(self):
        """Process jobs from queue, ensuring only one job runs at a time."""
        while True:
            try:
                entry = await self._base_ui.message_queue.get_ready_or_idle(
                    lambda: create_idle_compaction_job(self._base_ui)
                )
                try:
                    await settle_previous_job(self._base_ui.running_llm_task)
                    await self._run_queued_job(entry)
                finally:
                    # Also when quitting ends the loop mid-job.
                    self._base_ui.message_queue.task_done()
            except asyncio.CancelledError:
                break
            except RuntimeError as e:
                # Event loop closed during shutdown.
                logger.error(f"RuntimeError in message queue loop: {e}")
                break
            except Exception as e:
                logger.error(f"Error in message queue loop: {e}")
                try:
                    await asyncio.sleep(CFG.LLM_UI_STATUS_INTERVAL / 1000)
                except RuntimeError:
                    break

    def submit_user_message(
        self,
        llm_task: AnyTask,
        user_message: str,
        source: "InputProvenance | None" = KEYBOARD_INPUT,
    ) -> None:
        """Queue *user_message* for `llm_task`; prefer `submit_message` for
        this UI's own current task."""
        owner = self._base_ui
        parent_multi_ui = owner.multi_ui_parent
        if parent_multi_ui is not None:
            # The parent broadcasts and records the message once.
            return parent_multi_ui.submit_user_message(llm_task, user_message, source)
        if not is_unattended_input(source):  # nobody typed a notice
            owner.record_submitted_message(user_message)
        # Mid-turn the message only joins the queue; the marker says so.
        marker = "⏳" if owner.is_thinking else "💬"
        submit_user_message_via_queue(
            append_to_output=owner.append_to_output,
            stream_ai_response=lambda task, text, attachments: owner.stream_ai_response(
                cast("LLMTask", task), text, attachments
            ),
            queue=self._base_ui.message_queue,
            attachment_sources=[owner],
            echo_targets=[owner],
            llm_task=llm_task,
            user_message=user_message,
            marker=marker,
            append_markdown=owner.display.append_markdown,
            source=source,
        )

    def submit_message(
        self, user_message: str, source: "InputProvenance | None" = KEYBOARD_INPUT
    ) -> None:
        """Queue *user_message* for the next turn (Ctrl+G sends it sooner)."""
        self._base_ui.submit_user_message(self._base_ui.llm_task, user_message, source)

    def withdraw_message(
        self, user_message: str, source: "InputProvenance | None"
    ) -> None:
        """Drop the queued message `submit_message` was given, if still waiting."""
        entry = self.effective_message_queue.find_pending(user_message, source)
        if entry is not None:
            self._base_ui.delete_queued_message(entry)

    def submit_message_now(
        self,
        user_message: str,
        source: "InputProvenance | None" = None,
        may_interrupt: bool = True,
        move_shell: bool | None = None,
    ) -> DeliveryReport:
        """Send this message promptly without flushing other queued drafts.

        *move_shell* says whether a running command may step aside for it; a
        spoken message passes the run's `LLM_VOICE_MOVES_SHELL_ENABLED` setting here
        rather than asking for the interrupt it deliberately does not do.
        """
        self._base_ui.submit_message(user_message, source)
        return self._base_ui.send_queued_messages_now(
            may_interrupt=may_interrupt,
            only_ready=True,
            immediate_entry=self.effective_message_queue.peek_latest(),
            move_shell=move_shell,
        )

    async def _run_queued_job(self, entry: "QueuedMessage") -> None:
        """Run one queued job to completion, absorbing its failure, and raise
        `CancelledError` when the loop was cancelled meanwhile (quitting),
        even if the job absorbed the cancel."""
        current_task = asyncio.create_task(entry.run())
        self._base_ui.running_llm_task = current_task
        try:
            await current_task
        except asyncio.CancelledError:
            await settle_previous_job(current_task)
        except Exception as e:
            logger.error(f"Error executing job: {e}")
        finally:
            self._base_ui.running_llm_task = None
        raise_if_cancelling()
