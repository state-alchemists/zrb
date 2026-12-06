"""Key bindings for the default `UI`.

`setup_app_keybindings` is a registration table: it wires each
prompt-toolkit key to a thin closure that delegates to a named `_on_*`
handler method. The involved handlers (Enter dispatch, clipboard and bracketed
paste) live in those methods rather than as nested closures, so each is a
reviewable, individually testable unit.
"""

from __future__ import annotations

import asyncio
import os
import select
import unicodedata
from collections import deque
from typing import TYPE_CHECKING

from zrb.config.config import CFG
from zrb.llm.capabilities.hook.contracts.interface import HookEvent
from zrb.llm.contracts.shared.ambient_state import get_session_ownership_key
from zrb.llm.contracts.util.attachment import (
    get_media_type,
    get_pasted_attachment_paths,
    normalize_attachments,
)
from zrb.llm.contracts.util.image_scale import scale_image_bytes
from zrb.llm.presentation.ui.base.queue_delivery import describe_delivery
from zrb.llm.presentation.ui.default.app.keybinding import page_output
from zrb.util.cli.style import remove_style, stylize_error, stylize_muted

if TYPE_CHECKING:
    from typing import Any

    from prompt_toolkit import Application
    from prompt_toolkit.key_binding import KeyBindings, KeyPressEvent
    from prompt_toolkit.key_binding.key_processor import KeyProcessor

    from zrb.llm.presentation.ui.default.ui import UI
    from zrb.task.any_task import AnyTask


class UIKeybindings:
    """Application key bindings for the default UI."""

    def __init__(self, ui: "UI") -> None:
        self._ui = ui
        self._in_unbracketed_paste_batch = False

    def attach_to_application(self, app: "Application") -> None:
        """Observe key batches so unbracketed pastes are told from typeahead."""
        app.key_processor.before_key_press.add_handler(self._on_before_key_press)
        app.key_processor.after_key_press.add_handler(self._on_after_key_press)

    def _on_before_key_press(self, key_processor: "KeyProcessor") -> None:
        queued = self._get_queue_from_processor(key_processor)
        if queued is None or not _is_paste_key_sequence(queued):
            return
        # lazy: heavy third-party
        from prompt_toolkit.application import get_app

        if any(_is_newline_key(kp) for kp in queued) or self._has_unread_stdin(
            get_app()
        ):
            self._in_unbracketed_paste_batch = True

    def _on_after_key_press(self, key_processor: "KeyProcessor") -> None:
        if not self._in_unbracketed_paste_batch:
            return
        # lazy: heavy third-party
        from prompt_toolkit.application import get_app

        if self._get_queue_from_processor(
            key_processor
        ) is None and not self._has_unread_stdin(get_app()):
            self._in_unbracketed_paste_batch = False

    def setup_app_keybindings(  # noqa: C901 -- closure-inflated factory; radon score <= 4
        self, app_keybindings: "KeyBindings", llm_task: "AnyTask"
    ):
        # lazy: heavy third-party
        from prompt_toolkit.application import get_app
        from prompt_toolkit.filters import Condition, has_completions, has_selection
        from prompt_toolkit.keys import Keys

        ui = self._ui

        def is_side_question_focused() -> bool:
            window = getattr(ui, "side_question_window", None)
            return window is not None and get_app().layout.has_focus(window)

        side_question_focused = Condition(is_side_question_focused)

        # A choice widget owns Enter/space/Up/Down while active; the handlers
        # below apply when focus has moved to another pane, and the pane-local
        # bindings wire the same actions into the input/output controls.
        viewing_sub_agent = Condition(
            lambda: getattr(ui, "viewing_agent_id", None) is not None
        )
        active_choice = Condition(
            lambda: getattr(ui, "selection_part", None) is not None
            and ui.selection_part.has_active_choice()
        )
        no_active_choice = ~active_choice

        @app_keybindings.add("up", filter=active_choice)
        def _(event):
            self._on_choice_cursor(event, -1)

        @app_keybindings.add("down", filter=active_choice)
        def _(event):
            self._on_choice_cursor(event, 1)

        @app_keybindings.add("enter", filter=active_choice)
        def _(event):
            self._on_choice_confirm(event)

        @app_keybindings.add("space", filter=active_choice)
        def _(event):
            self._on_choice_toggle(event)

        # Paging walks the transcript whatever pane holds the focus. The output
        # pane binds the same keys for its own focus and the `/btw` panel pages
        # itself; the choice panel binds neither, and a docked panel leaves
        # the transcript visible, so without these two an active choice would
        # freeze the transcript the user wants to read.
        @app_keybindings.add("pageup")
        def _(event):
            self._on_page_output(event, -1)

        @app_keybindings.add("pagedown")
        def _(event):
            self._on_page_output(event, 1)

        # Ctrl+K toggles focus between panes; the panes bind no Tab/Shift+Tab
        # traversal (app/layout.py, app/keybinding.py), so Shift+Tab stays free
        # for mode cycling.
        @app_keybindings.add("c-k", filter=no_active_choice)
        def _(event):
            self._on_toggle_focus(event)

        @app_keybindings.add("c-c")
        @app_keybindings.add("escape", "c")
        def _(event):
            self._on_copy_or_clear(event)

        @app_keybindings.add("c-d")
        def _(event):
            self._on_exit_if_empty(event)

        @app_keybindings.add("c-v")
        @app_keybindings.add("escape", "v")
        def _(event):
            # Capture clipboard synchronously: prompt_toolkit may recycle the
            # event object before the async handler runs.
            clipboard = event.app.clipboard
            task = asyncio.create_task(self._on_clipboard_paste(clipboard))
            ui.background_tasks.add(task)
            task.add_done_callback(ui.background_tasks.discard)

        # Overrides prompt_toolkit's own paste binding, so a paste that is only
        # file paths attaches the files instead of typing the paths.
        @app_keybindings.add(Keys.BracketedPaste)
        def _(event):
            self._on_bracketed_paste(event)

        @app_keybindings.add("escape")
        def _(event):
            self._on_escape(event)

        # While the `/btw` panel holds the focus, a typed character starts a
        # message: the panel is a read-only answer view, so it forwards the text
        # to the input. This is an application-level binding, not a key binding
        # on the panel, so the exact bindings above and below (Enter, Ctrl+X,
        # Ctrl+G) still win — and it is a catch-all, so characters outside ASCII
        # reach it too.
        @app_keybindings.add(Keys.Any, filter=side_question_focused)
        def _(event):
            self._on_side_question_typed(event)

        @app_keybindings.add("left", filter=viewing_sub_agent)
        def _(event):
            # Filtered so Left still moves the input cursor outside agent view.
            ui.exit_agent_view()

        @app_keybindings.add("enter", filter=no_active_choice)
        def _(event):
            self._on_enter(event, llm_task)

        @app_keybindings.add("c-y")
        def _(event):
            ui.toggle_yolo()

        # Ctrl+O toggles the collapsible block at (or just before) the output
        # cursor. Unfiltered: `toggle_collapsible_block` itself routes to the
        # viewed sub-agent's scope when one is shown.
        @app_keybindings.add("c-o")
        def _(event):
            ui.toggle_collapsible_block()

        # Ctrl+X drops the queued message Up Arrow has recalled. The handler
        # ignores the keypress when nothing is recalled, so it stays free for
        # whatever else the terminal would do with it.
        @app_keybindings.add("c-x")
        def _(event):
            self._on_delete_queued(event)

        # Ctrl+G sends the queued messages into the running turn instead of
        # waiting for it to end. An application binding outranks
        # prompt_toolkit's own, so this takes the key from the default
        # "cancel completion" binding — hence the completion and selection
        # guards, which let those keep the key.
        @app_keybindings.add(
            "c-g",
            filter=no_active_choice & ~has_completions & ~has_selection,
        )
        def _(event):
            self._on_send_queued_now(event)

        if CFG.IS_TERMUX:
            # On Termux, Tab and Shift+Tab are indistinguishable (both byte 0x09),
            # so Shift+Tab never arrives — bind plain Tab to mode cycling there.
            @app_keybindings.add("tab", filter=no_active_choice & ~has_completions)
            def _(event):
                self._on_cycle_mode(event)

        else:
            # Shift+Tab cycles normal → accept-edits → plan. Gated so completion
            # menus and choice widgets keep their own back-tab navigation.
            @app_keybindings.add("s-tab", filter=no_active_choice & ~has_completions)
            def _(event):
                self._on_cycle_mode(event)

        @app_keybindings.add("c-j", filter=no_active_choice)  # Ctrl+J / Ctrl+Enter
        @app_keybindings.add("c-space", filter=no_active_choice)  # Ctrl+Space fallback
        def _(event):
            event.current_buffer.insert_text("\n")

    def _on_choice_cursor(self, event: Any, delta: int) -> None:
        self._ui.selection_part.move_choice_cursor(delta)

    def _on_choice_confirm(self, event: Any) -> None:
        self._ui.selection_part.confirm_choice()

    def _on_choice_toggle(self, event: Any) -> None:
        self._ui.selection_part.toggle_choice_current()

    def _on_page_output(self, event: "KeyPressEvent", direction: int) -> None:
        """PageUp/PageDown: move the transcript, not whichever pane has focus."""
        page_output(self._ui.output_field, event, direction, self._ui.output_follow)

    def _on_toggle_focus(self, event: Any) -> None:
        ui = self._ui
        if event.app.layout.has_focus(ui.input_field):
            event.app.layout.focus(ui.output_field)
        else:
            event.app.layout.focus(ui.input_field)

    def _on_copy_or_clear(self, event: Any) -> None:
        """Ctrl+C / Esc,C — copy selection, clear the draft, or exit.

        The output buffer holds raw ANSI codes (e.g. muted tool-call
        detail); strip them so the clipboard gets plain text.
        """
        ui = self._ui
        focused = event.app.current_buffer
        if focused.selection_state:
            data = focused.copy_selection()
            data.text = remove_style(data.text)
            if event.app.clipboard:
                event.app.clipboard.set_data(data)
            focused.exit_selection()
            CFG.LOGGER.info("Ctrl+C copied a selection; press it again to exit")
            return
        # The draft lives in the input field, not in whichever pane has focus:
        # the output pane is `focus_on_click`, and reading its transcript as a
        # draft is what swallows the exit keypress.
        draft = ui.input_field.buffer
        if draft.text.strip() != "":
            draft.reset()
            CFG.LOGGER.info("Ctrl+C cleared the input draft; press it again to exit")
            return
        # No flush: the app is exiting.
        ui.cancel_pending_confirmations(flush=False)
        # `is_turn_running`, not `running_llm_task`: under a MultiUI the parent
        # runs the turn, and this UI's own task slot stays empty. The cancel and
        # its `turn_cancelled` Stop live in `cancel_current_turn`, so a turn cut
        # here is announced exactly once however many keys were pressed.
        if ui.is_turn_running:
            ui.cancel_current_turn("ctrl_c", flush=False)
            ui.append_to_output("\n<Esc> Canceled")
        else:
            # An idle exit: nothing was cut, so the payload must not say so.
            ui.execute_hook(
                HookEvent.STOP,
                {"reason": "ctrl_c", "session": ui.conversation_session_name},
            )
        event.app.exit()

    def _on_exit_if_empty(self, event: Any) -> None:
        """Ctrl+D — exit when the input draft is empty."""
        ui = self._ui
        if ui.input_field.buffer.text != "":
            return
        ui.cancel_pending_confirmations(flush=False)
        # `cancel_current_turn` cancels, announces and fires the Stop.
        if ui.is_turn_running:
            ui.cancel_current_turn("ctrl_d", flush=False)
        event.app.exit()

    async def _on_clipboard_paste(self, clipboard: Any) -> None:
        """Paste an image from the clipboard, or fall back to text."""
        # lazy: tests patch `zrb.util.clipboard.get_clipboard_image`
        # at the source path; hoisting would bind the name at
        # module-load and bypass the mock.
        from zrb.util.clipboard import get_clipboard_image, missing_tool_hint

        ui = self._ui
        img_bytes = await get_clipboard_image()
        if img_bytes is not None:
            # lazy: zrb internal (heavy via transitive)
            from zrb.llm.engine.agent.types import BinaryContent

            scaled = scale_image_bytes(img_bytes, media_type="image/png")
            if scaled.rejected is not None:
                ui.append_to_output(
                    stylize_error(f"\n  ❌ Clipboard image {scaled.rejected}.\n")
                )
                ui.invalidate_ui()
                return
            attachment = BinaryContent(data=scaled.data, media_type=scaled.media_type)
            ui.pending_attachments.append(attachment)
            size_kb = scaled.final_bytes / 1024
            if scaled.scaled:
                saved_kb = scaled.saved_bytes / 1024
                msg = (
                    f"\n  📸 Image pasted from clipboard ({size_kb:.1f} KB, "
                    f"scaled — saved {saved_kb:.1f} KB)\n"
                )
            else:
                msg = f"\n  📸 Image pasted from clipboard ({size_kb:.1f} KB)\n"
            ui.append_to_output(stylize_muted(msg))
            ui.invalidate_ui()
        else:
            hint = missing_tool_hint()
            if hint:
                ui.append_to_output(
                    stylize_error(f"\n  ❌ No image in clipboard.\n{hint}")
                )
                ui.invalidate_ui()
            elif clipboard:
                # Target input_field: focus may be on the read-only output pane.
                # lazy: heavy third-party
                from prompt_toolkit.application import get_app as _get_app

                _get_app().layout.focus(ui.input_field)
                ui.input_field.buffer.paste_clipboard_data(clipboard.get_data())

    def _on_bracketed_paste(self, event: "KeyPressEvent") -> None:
        """Attach a paste of file paths; insert any other paste as text.

        iTerm2 answers Cmd+V on a clipboard image with "Save to Temp File and
        Paste Path", and dragging a file into a terminal pastes its path.
        """
        # The line-ending normalization prompt_toolkit's own binding does.
        data = event.data.replace("\r\n", "\n").replace("\r", "\n")
        paths = get_pasted_attachment_paths(data)
        if paths is None:
            # Target input_field: focus may be on the read-only output pane.
            event.app.layout.focus(self._ui.input_field)
            self._ui.input_field.buffer.insert_text(data)
            return
        for path in paths:
            self._attach_pasted_path(path)
        self._ui.display.invalidate_ui()

    def _attach_pasted_path(self, path: str) -> None:
        """Queue one pasted file the way `/attach` does.

        An image is read now, not at submit: iTerm2's pasted image is a temp
        file that may be cleaned up first. Anything else stays a path, since
        submit normalizes again and would read a PDF's extracted text as one.
        """
        ui = self._ui
        media_type = get_media_type(path) or ""
        if not media_type.startswith("image/"):
            ui.submit_attachment(path)
            return

        def report_error(message: str) -> None:
            ui.append_to_output(stylize_error(f"\n  ❌ {message}\n"))

        name = os.path.basename(path)
        # `/attach` queues the path itself; a paste of it is the same file.
        if path in ui.pending_attachments:
            ui.append_to_output(stylize_error(f"\n  📎 Already attached: {name}\n"))
            return
        for attachment in normalize_attachments([path], print_fn=report_error):
            # Same bytes, same image: rejected like `/attach`'s repeated path.
            if attachment in ui.pending_attachments:
                ui.append_to_output(stylize_error(f"\n  📎 Already attached: {name}\n"))
                continue
            ui.pending_attachments.append(attachment)
            ui.append_to_output(stylize_muted(f"\n  📎 Attached: {name}\n"))

    def _on_delete_queued(self, event: "KeyPressEvent") -> None:
        """Ctrl+X drops the queued message Up Arrow has recalled, if any.

        Only from the input field: with focus in the output pane a leftover
        recall must not be deleted out of sight.
        """
        ui = self._ui
        if not event.app.layout.has_focus(ui.input_field):
            return
        ui.handle_delete_queued(event)

    def _on_send_queued_now(self, event: "KeyPressEvent") -> None:
        """Ctrl+G sends the queued messages into the running turn, now.

        The draft is left alone: Ctrl+G is not a submit, so a command in the
        draft is not run and the text the user typed is not lost.
        """
        ui = self._ui
        report = ui.send_queued_messages_now()
        ui.append_to_output(stylize_muted(f"\n  ⏩ {describe_delivery(report)}\n"))
        ui.invalidate_ui()

    def _on_side_question_typed(self, event: "KeyPressEvent") -> None:
        """Send a character typed while the `/btw` panel has focus to the input."""
        self._ui.handle_side_question_typed_text(event.data)

    def _on_escape(self, event: Any) -> None:
        ui = self._ui
        # The `/btw` panel is the topmost thing on screen: Esc closes it, and
        # only the next Esc reaches the turn or a pending prompt underneath.
        if getattr(ui, "is_side_question_active", False):
            ui.dismiss_side_question()
            return
        ui.cancel_pending_confirmations()
        # In agent view, Esc cancels the sub-agent's work only; Left leaves
        # the view and the main task is untouched.
        if getattr(ui, "viewing_agent_id", None) is not None:
            ui.cancel_viewed_agent()
            return
        # `is_turn_running`, not `running_llm_task`: under a MultiUI the
        # parent runs the turn, and this UI's own task slot stays empty.
        if ui.is_turn_running:
            ui.cancel_current_turn("escape")
            ui.append_to_output("\n<Esc> Canceled")

    def _on_enter(self, event: Any, llm_task: "AnyTask") -> None:
        ui = self._ui
        # An unbracketed multi-line paste sends each newline as Enter while the
        # remaining bytes are already waiting in the key queue or on stdin.
        # Turn those embedded Enters into newlines so the paste stays one draft.
        if event.app.layout.has_focus(ui.input_field) and self._has_queued_paste_input(
            event
        ):
            self._insert_pasted_newline(event)
            return

        # Enter closes the `/btw` panel wherever the focus is, before the draft
        # can use the key. A prompt waiting for an answer is the exception: the
        # command check runs before `handle_confirmation`, so the panel check
        # cannot move after it without swallowing the command.
        if getattr(ui, "is_side_question_active", False) and not getattr(
            ui, "is_waiting_for_answer", False
        ):
            ui.dismiss_side_question()
            return

        # With focus on the output pane, current_buffer is the transcript;
        # submitting it would send the whole pane as input. Refocus instead.
        if not event.app.layout.has_focus(ui.input_field):
            event.app.layout.focus(ui.input_field)
            return

        if self._handle_multiline(event):
            return

        # A mid-turn command (`/btw`, stopping a recording) runs ahead of
        # everything else, so it is never taken as the answer to a pending
        # approval or sent to a viewed sub-agent.
        text = event.current_buffer.text
        if self._is_thinking_command(text):
            event.current_buffer.reset()
            ui.schedule_command(text, guarded=False)
            return

        if ui.handle_confirmation(event):
            return

        # A queued message recalled with Up is edited in place, not resubmitted.
        if ui.handle_enter_queued_edit(event):
            return

        self._handle_enter_dispatch(event, llm_task)

    def _on_cycle_mode(self, event: Any) -> None:
        self._ui.cycle_mode()

    def _has_queued_paste_input(self, event: "KeyPressEvent") -> bool:
        """Whether this Enter is embedded inside an unbracketed paste payload.

        Ordinary typeahead (`first`, Enter, `second`) and non-text terminal
        events (mouse, CPR, arrows, Ctrl keys) stay untouched: Enter only
        becomes a newline when remaining queued keys are exclusively pasteable
        text and either include another newline/LF or belong to an active
        multi-key paste batch (including across POSIX stdin read boundaries).
        """
        queued = self._get_queued_keys(event.app)
        if queued is not None:
            if not _is_paste_key_sequence(queued):
                return False
            if any(_is_newline_key(kp) for kp in queued):
                return True
            return self._in_unbracketed_paste_batch
        return self._in_unbracketed_paste_batch and self._has_unread_stdin(event.app)

    def _get_queued_keys(self, app: object) -> "deque[object] | None":
        return self._get_queue_from_processor(getattr(app, "key_processor", None))

    def _get_queue_from_processor(
        self, key_processor: object
    ) -> "deque[object] | None":
        input_queue = getattr(key_processor, "input_queue", None)
        if isinstance(input_queue, deque) and len(input_queue) > 0:
            return input_queue
        return None

    def _has_unread_stdin(self, app: object) -> bool:
        """Whether POSIX stdin still holds unread bytes past the current chunk."""
        if os.name == "nt":
            return False
        app_input = getattr(app, "input", None)
        stdin_reader = getattr(app_input, "stdin_reader", None)
        if stdin_reader is None or getattr(stdin_reader, "closed", True):
            return False
        stdin_fd = getattr(stdin_reader, "stdin_fd", None)
        if not isinstance(stdin_fd, int) or stdin_fd < 0:
            return False
        try:
            readable, _, _ = select.select([stdin_fd], [], [], 0)
        except (OSError, ValueError):
            return False
        return bool(readable)

    def _insert_pasted_newline(self, event: "KeyPressEvent") -> None:
        """Insert one newline for an embedded paste Enter, collapsing CRLF."""
        queued = self._get_queued_keys(event.app)
        if queued is not None and _is_linefeed_key(queued[0]):
            # The paired LF follows on the `c-j` binding and inserts `\n`.
            return
        event.current_buffer.insert_text("\n")

    def _handle_multiline(self, event) -> bool:
        """A trailing backslash with the cursor at the end becomes a newline."""
        buff = event.current_buffer
        text = buff.text
        if buff.cursor_position != len(text) or not text.endswith("\\"):
            return False
        buff.delete_before_cursor(count=1)
        buff.insert_text("\n")
        return True

    def _is_thinking_command(self, text: str) -> bool:
        return bool(text.strip()) and (
            self._ui.classify_input(text) == "thinking_command"
        )

    def _handle_enter_dispatch(self, event: Any, llm_task: "AnyTask") -> None:
        """Route submitted text to a sub-agent, a command, or the LLM."""
        ui = self._ui
        buff = event.current_buffer
        text = buff.text
        if not text.strip():
            return

        # In agent view every Enter is a message to the sub-agent, never a command.
        viewing_agent_id = getattr(ui, "viewing_agent_id", None)
        if viewing_agent_id is not None:
            session_id = get_session_ownership_key(ui.conversation_session_name)
            agent_id = viewing_agent_id
            message = text
            buff.reset()
            ui.reset_previous_recall()

            async def _send_to_sub_agent():
                # lazy: transitively heavy via internal — live_session.py
                # imports run_agent (zrb.llm.engine.agent.run.runner), which pulls
                # in pydantic_ai.
                from zrb.llm.orchestration.subagent.live_session import (
                    live_subagent_session_registry,
                )

                await live_subagent_session_registry.send_message(
                    session_id, agent_id, message
                )
                # Echo into the sub-agent's buffer so its live view reads as a chat.
                entry = live_subagent_session_registry.get(session_id, agent_id)
                if entry is not None:
                    entry.buffered_ui.append_to_output(f"\n💬 {message.strip()}\n")

            task = asyncio.create_task(_send_to_sub_agent())
            ui.background_tasks.add(task)
            task.add_done_callback(ui.background_tasks.discard)
            return

        # Classify by recognition, not "/" prefix: command tokens are
        # user-configurable (e.g. ">" for redirect).
        kind = ui.classify_input(text)

        # Other commands mutate session state, so they wait out a response;
        # the buffer is kept for resubmission.
        if kind == "command":
            if ui.is_thinking:
                return
            buff.reset()
            ui.reset_previous_recall()
            ui.schedule_command(text)
            return

        # A plain message submitted mid-response is queued for the next turn.
        # Recording happens at the submit boundary (`submit_user_message`), so
        # the buffer's own history is left alone here — no double record.
        ui.submit_user_message(llm_task, text)
        buff.reset()
        ui.reset_previous_recall()


def _is_linefeed_key(key_press: object) -> bool:
    """Whether *key_press* is the LF half of a CRLF sequence."""
    return (
        getattr(key_press, "data", None) == "\n"
        or getattr(key_press, "key", None) == "c-j"
    )


def _is_newline_key(key_press: object) -> bool:
    """Whether *key_press* is CR or LF."""
    return (
        _is_linefeed_key(key_press)
        or getattr(key_press, "data", None) == "\r"
        or getattr(key_press, "key", None) == "c-m"
    )


def _is_paste_key(key_press: object) -> bool:
    """Whether *key_press* can appear in an unbracketed text paste."""
    key = getattr(key_press, "key", None)
    data = getattr(key_press, "data", None)
    if not isinstance(key, str) or not isinstance(data, str) or not data:
        return False
    if key in ("c-m", "c-j", "c-i"):
        return data in ("\r", "\n", "\t")
    return len(key) == 1 and key == data and unicodedata.category(data) != "Cc"


def _is_paste_key_sequence(keys: "deque[object]") -> bool:
    """Whether every queued keypress is pasteable text (no mouse/control keys)."""
    return bool(keys) and all(_is_paste_key(kp) for kp in keys)
