"""Application lifecycle for the default `UI`.

Owns `run_async` (start triggers, message loop, system-info loop, refresh
loop; tear them down on exit) plus the periodic refresh / scroll-to-bottom
helpers.
"""

from __future__ import annotations

import asyncio
import traceback as tb_lib
from collections.abc import Callable
from typing import TYPE_CHECKING

from zrb.config.config import CFG
from zrb.llm.capabilities.session_message.inbox_watcher import SessionInboxWatcher
from zrb.llm.capabilities.snapshot.manager import GIT_MISSING_REASON
from zrb.llm.contracts.shared.input_source import SESSION_INPUT, is_user_input
from zrb.llm.presentation.ui.default.app.focus import invalidate_app
from zrb.llm.presentation.ui.default.repaint_cadence import active_repaint_seconds
from zrb.util.cli.style import stylize_muted, stylize_warning
from zrb.util.exception import exception_summary

if TYPE_CHECKING:
    from zrb.llm.capabilities.snapshot.manager import SnapshotManager, SnapshotProgress
    from zrb.llm.contracts.shared.input_source import InputProvenance
    from zrb.llm.presentation.ui.default.ui import UI


# Repaint cadences for the default UI's own loop. Fast while something is
# happening on screen — the working dots, a confirmation waiting — at
# `active_repaint_seconds()`, and slow when it is still, where the interval is
# `LLM_UI_REFRESH_INTERVAL`, floored at the active cadence so a mistyped zero
# cannot spin the loop.


def idle_repaint_seconds() -> float:
    """How long a still screen waits for its next repaint.

    Read per iteration rather than at import, so a changed setting takes effect
    on the next wait, and floored at the active cadence so a mistyped zero
    cannot spin the loop. Public because the default UI's cadence is what a
    reader of `LLM_UI_REFRESH_INTERVAL` is asking about.
    """
    return max(active_repaint_seconds(), CFG.LLM_UI_REFRESH_INTERVAL / 1000)


class UILifecycle:
    """Background-task lifecycle and exit handling for the default UI."""

    def __init__(self, ui: "UI") -> None:
        self._ui = ui
        self._init_snapshot_task: asyncio.Task | None = None
        self._session_inbox_task: asyncio.Task | None = None

    async def cleanup_background_tasks(self):
        """Cancel and clean up all background tasks, after the hooks still
        running get `CFG.HOOKS_EXIT_TIMEOUT` to finish."""
        ui = self._ui
        await ui.drain_hook_tasks(CFG.HOOKS_EXIT_TIMEOUT / 1000)
        await self._cancel_and_discard(ui.process_messages_task)

        while not ui.message_queue.empty():
            try:
                ui.message_queue.get_nowait()
                ui.message_queue.task_done()
            except asyncio.QueueEmpty:
                break

        for trigger_task in ui.trigger_tasks:
            await self._cancel_and_discard(trigger_task)
        ui.trigger_tasks.clear()

        await self._cancel_and_discard(ui.system_info_task)
        await self._cancel_and_discard(ui.refresh_task)
        # Cancelling stops the coroutine, so no progress line reaches a
        # torn-down UI; a git command already running in its worker thread
        # still finishes, bounded by the snapshot's own git timeout.
        await self._cancel_and_discard(self._init_snapshot_task)
        self._init_snapshot_task = None
        # Awaited, not only cancelled: its `finally` marks this chat's presence
        # record ended, and a process that exits first leaves it looking live.
        await self._cancel_and_discard(self._session_inbox_task)
        self._session_inbox_task = None
        # Whatever is left — an async command's action, a message to a
        # sub-agent — is cancelled here too, since Ctrl+C and Ctrl+D exit the
        # app without passing through `on_exit`.
        for task in list(ui.background_tasks):
            if not task.done():
                task.cancel()

    def handle_application_run_error(self, exc: Exception):
        """Handle error during application.run_async (public API)."""
        self._ui.append_to_output(
            f"[Error: {exception_summary(exc)}]\n{tb_lib.format_exc()}"
        )

    async def run_async(self):
        """Run the application and manage triggers."""
        ui = self._ui
        if ui.snapshot_manager is not None:
            # Started first so it takes the snapshot lock before the first
            # turn's snapshot; the UI does not wait for it.
            self._init_snapshot_task = ui.application.create_background_task(
                _take_init_snapshot(ui.snapshot_manager, ui)
            )
            self._track_background(self._init_snapshot_task)
        for trigger_fn in ui.triggers:
            trigger_task = ui.application.create_background_task(
                ui.trigger_loop(trigger_fn)
            )
            ui.trigger_tasks.append(trigger_task)

        ui.process_messages_task = ui.application.create_background_task(
            ui.process_messages_loop()
        )
        self._track_background(ui.process_messages_task)

        ui.system_info_task = ui.application.create_background_task(
            ui.update_system_info_loop()
        )
        self._track_background(ui.system_info_task)

        ui.refresh_task = ui.application.create_background_task(self._refresh_loop())
        self._track_background(ui.refresh_task)

        self._session_inbox_task = ui.application.create_background_task(
            create_session_inbox_watcher(ui).run()
        )
        self._track_background(self._session_inbox_task)

        try:
            ui.capture.start()
            await ui.update_system_info()
            return await ui.application.run_async()
        finally:
            # Nested `finally`s: the capture teardown, the buffered output and
            # the background tasks each get their chance even when an earlier
            # step fails — a closed stdout pipe, for instance — and the pending
            # history is flushed last, whatever happened.
            try:
                try:
                    try:
                        ui.capture.stop()
                        ui.capture.show_buffered_output()
                    finally:
                        await self.cleanup_background_tasks()
                finally:
                    ui.capture.close()
            finally:
                ui.previous_messages.close()

    def scroll_output_to_bottom(self):
        """Scroll the output field to the bottom, unless the reader has moved away.

        The refresh loop repaints while the input field has the focus, which is
        exactly when a reply is being read while the next message is typed.
        Following the tail is this method's job; staying out of the reader's way
        is `output_follow`'s.
        """
        if not self._ui.output_follow.following:
            return
        try:
            buffer = self._ui.output_field.buffer
            if buffer.cursor_position != len(buffer.text):
                buffer.cursor_position = len(buffer.text)
        except Exception as e:
            CFG.LOGGER.debug(f"Scroll-to-bottom failed: {e}")

    def resume_output_follow(self, source: "InputProvenance | None") -> None:
        """Follow the tail again, and go there now — for the user's own words.

        A sent message is followed by the reply the user is waiting for, so the
        pane returns to the bottom even when they had scrolled up to read while
        typing. It is moved rather than only marked as following: the append path
        re-reads "was the reader at the tail?" from the cursor on every chunk, so
        a flag on its own is undone by the reply's first chunk before the refresh
        loop can act on it.

        Only what the user said moves them there. A background command's notice
        is not a reply being waited for, and a sub-agent's message is not the
        user's at all; the view stays where they put it while those land.
        """
        if not is_user_input(source):
            return
        self._ui.output_follow.resume()
        self.scroll_output_to_bottom()

    def handle_first_render(self):
        """Handle the first render event (public API)."""
        self.on_first_render(self._ui.application)

    def on_first_render(self, app) -> None:
        """Submit the initial message exactly once on first render."""
        ui = self._ui
        # Remove the exact bound method registered (`ui.on_first_render`, not
        # this part's), or the initial message resubmits every frame.
        ui.application.after_render.remove_handler(ui.on_first_render)
        # `None`: a startup message is not a keystroke, so it carries no input
        # provenance rather than claiming the keyboard's.
        ui.submit_message(ui.initial_message, None)

    def invalidate_ui(self):
        invalidate_app("UI")

    def on_exit(self):
        # lazy: heavy third-party
        from prompt_toolkit.application import get_app

        try:
            get_app().exit()
        except Exception:
            # Already torn down.
            pass

        # Hook tasks are left to `cleanup_background_tasks`, which lets them
        # finish first.
        for task in self._ui.background_tasks - self._ui.hook_tasks:
            if not task.done():
                task.cancel()

    def _track_background(self, task: asyncio.Task | None) -> None:
        """Add a task to `background_tasks` to prevent premature GC."""
        if task is not None:
            self._ui.background_tasks.add(task)

    async def _cancel_and_discard(self, task: asyncio.Task | None) -> None:
        """Cancel `task`, await its termination, and drop it from the set."""
        if task is None:
            return
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, RuntimeError):
            pass
        finally:
            self._ui.background_tasks.discard(task)

    async def _refresh_loop(self):
        """Periodically invalidate UI to fix artifacts/lag."""
        # lazy: heavy third-party
        from prompt_toolkit.application import get_app

        ui = self._ui
        while True:
            try:
                app = get_app()
                app.invalidate()
                if app.layout.has_focus(ui.input_field):
                    self.scroll_output_to_bottom()
            except Exception as e:
                # A transient render error must not kill the loop.
                CFG.LOGGER.debug(f"Refresh loop repaint failed: {e}")
            try:
                # Fast refresh animates thinking/confirmation; slow saves CPU.
                if ui.is_thinking or ui.confirmation.current is not None:
                    await asyncio.sleep(active_repaint_seconds())
                else:
                    await asyncio.sleep(idle_repaint_seconds())
            except RuntimeError:
                break


def create_session_inbox_watcher(ui: "UI") -> SessionInboxWatcher:
    """The reader that hands other sessions' messages to *ui* (ADR-0091).

    Messages go through `submit_message` like a background command's wake-up,
    and the count it guards on is the queue's, which the user's next message
    resets.
    """
    return SessionInboxWatcher(
        get_session_name=lambda: ui.conversation_session_name,
        deliver=lambda text: ui.submit_message(text, SESSION_INPUT),
        count_unattended=lambda: ui.effective_message_queue.unattended_session_messages,
        notify=lambda text: ui.append_to_output(stylize_muted(text)),
    )


async def _take_init_snapshot(snapshot_manager: "SnapshotManager", ui: "UI") -> None:
    await snapshot_manager.take_init_snapshot(
        on_progress=_create_snapshot_progress_handler(ui)
    )


def _create_snapshot_progress_handler(
    ui: "UI",
) -> "Callable[[SnapshotProgress], None]":
    """Create the progress handler for the initial workspace snapshot."""
    notices: list[str] = []

    def handler(event: "SnapshotProgress") -> None:
        stage, skipped, reason = event.stage, event.skipped, event.reason
        if stage == "start":
            message = "\n  📸 Taking initial workspace snapshot...\n"
        elif stage == "notice":
            notices.append(reason)
            return
        elif stage == "done":
            notes = [
                *notices,
                *([f"{skipped} unreadable files skipped"] if skipped else []),
            ]
            note = f" ({'; '.join(notes)})" if notes else ""
            message = f"\n  ✅ Initial workspace snapshot taken{note}\n"
        elif stage == "error" and reason == GIT_MISSING_REASON:
            return
        elif stage == "up-to-date":
            message = "\n  📸 Workspace snapshot up-to-date\n"
        elif stage == "error" and _is_rewind_off(ui):
            message = f"\n  ❗ Rewind is off for this session: {reason}.\n"
        elif stage == "error":
            message = (
                f"\n  ❗ Initial workspace snapshot failed: {reason}\n"
                "     /rewind starts from the next turn's snapshot.\n"
            )
        else:
            return
        styled = (
            stylize_warning(message) if stage == "error" else stylize_muted(message)
        )
        ui.append_to_output(styled)

    return handler


def _is_rewind_off(ui: "UI") -> bool:
    manager = ui.snapshot_manager
    return manager is not None and bool(manager.unavailable_reason)
