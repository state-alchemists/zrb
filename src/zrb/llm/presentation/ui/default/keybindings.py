"""Key bindings for the default `UI`.

`setup_app_keybindings` is a registration table: it wires each
prompt-toolkit key to a thin closure that delegates to a named `_handle_*`
method, so each involved handler (Enter dispatch, copy or exit) is a reviewable
unit rather than a nested closure. Paste handling lives in `keybindings_paste`.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from zrb.config.config import CFG
from zrb.llm.capabilities.hook.contracts.interface import HookEvent
from zrb.llm.contracts.shared.ambient_state import get_session_ownership_key
from zrb.llm.presentation.ui.base.queue_delivery import describe_delivery
from zrb.llm.presentation.ui.default.app.keybinding import page_output
from zrb.llm.presentation.ui.default.keybindings_paste import UIPaste
from zrb.util.cli.style import remove_selection_style, stylize_muted

if TYPE_CHECKING:
    from typing import Any

    from prompt_toolkit.filters import Filter
    from prompt_toolkit.key_binding import KeyBindings, KeyPressEvent

    from zrb.llm.presentation.ui.default.ui import UI
    from zrb.task.any_task import AnyTask


class UIKeybindings:
    """Application key bindings for the default UI."""

    def __init__(self, ui: "UI") -> None:
        self._ui = ui
        self._paste = UIPaste(ui)

    def setup_app_keybindings(
        self, app_keybindings: "KeyBindings", llm_task: "AnyTask"
    ):
        # lazy: heavy third-party
        from prompt_toolkit.application import get_app
        from prompt_toolkit.filters import Condition

        ui = self._ui

        def is_side_question_focused() -> bool:
            window = getattr(ui, "side_question_window", None)
            return window is not None and get_app().layout.has_focus(window)

        active_choice = Condition(
            lambda: getattr(ui, "selection_part", None) is not None
            and ui.selection_part.has_active_choice()
        )
        no_active_choice = ~active_choice
        viewing_sub_agent = Condition(
            lambda: getattr(ui, "viewing_agent_id", None) is not None
        )
        side_question_focused = Condition(is_side_question_focused)

        self._bind_choice_and_navigation_keys(
            app_keybindings, active_choice, no_active_choice, viewing_sub_agent
        )
        self._bind_editing_and_clipboard_keys(
            app_keybindings, no_active_choice, side_question_focused
        )
        self._bind_turn_control_keys(app_keybindings, llm_task, no_active_choice)

    def _bind_choice_and_navigation_keys(
        self,
        app_keybindings: "KeyBindings",
        active_choice: "Filter",
        no_active_choice: "Filter",
        viewing_sub_agent: "Filter",
    ) -> None:
        # lazy: heavy third-party
        from prompt_toolkit.filters import Condition

        ui = self._ui
        has_unseen_output = Condition(
            lambda: ui.output_follow.has_unseen_below(ui.output_field)
        )

        @app_keybindings.add("up", filter=active_choice)
        def _(event):
            self._handle_choice_cursor(event, -1)

        @app_keybindings.add("down", filter=active_choice)
        def _(event):
            self._handle_choice_cursor(event, 1)

        @app_keybindings.add("enter", filter=active_choice)
        def _(event):
            self._handle_choice_confirm(event)

        @app_keybindings.add("space", filter=active_choice)
        def _(event):
            self._handle_choice_toggle(event)

        @app_keybindings.add("pageup")
        def _(event):
            self._handle_page_output(event, -1)

        @app_keybindings.add("pagedown")
        def _(event):
            self._handle_page_output(event, 1)

        # Only while the pill advertises it: otherwise Ctrl+End is the input's
        # own "end of the draft".
        @app_keybindings.add("c-end", filter=has_unseen_output)
        def _(event):
            self._handle_jump_to_tail(event)

        @app_keybindings.add("c-k", filter=no_active_choice)
        def _(event):
            self._handle_toggle_focus(event)

        @app_keybindings.add("left", filter=viewing_sub_agent)
        def _(event):
            ui.exit_agent_view()

    def _bind_editing_and_clipboard_keys(
        self,
        app_keybindings: "KeyBindings",
        no_active_choice: "Filter",
        side_question_focused: "Filter",
    ) -> None:
        # lazy: heavy third-party
        from prompt_toolkit.keys import Keys

        ui = self._ui

        @app_keybindings.add("c-c")
        @app_keybindings.add("escape", "c")
        def _(event):
            self._handle_copy_or_clear(event)

        @app_keybindings.add("c-d")
        def _(event):
            self._handle_exit_if_empty(event)

        @app_keybindings.add("c-v")
        @app_keybindings.add("escape", "v")
        def _(event):
            clipboard = event.app.clipboard
            task = asyncio.create_task(self._paste.paste_from_clipboard(clipboard))
            ui.background_tasks.add(task)
            task.add_done_callback(ui.background_tasks.discard)

        @app_keybindings.add(Keys.BracketedPaste)
        def _(event):
            self._paste.paste_bracketed(event)

        @app_keybindings.add("escape")
        def _(event):
            self._handle_escape(event)

        @app_keybindings.add(Keys.Any, filter=side_question_focused)
        def _(event):
            self._handle_side_question_typed(event)

        @app_keybindings.add("c-j", filter=no_active_choice)
        @app_keybindings.add("c-space", filter=no_active_choice)
        def _(event):
            event.current_buffer.insert_text("\n")

    def _bind_turn_control_keys(
        self,
        app_keybindings: "KeyBindings",
        llm_task: "AnyTask",
        no_active_choice: "Filter",
    ) -> None:
        # lazy: heavy third-party
        from prompt_toolkit.filters import has_completions, has_selection

        ui = self._ui

        @app_keybindings.add("enter", filter=no_active_choice)
        def _(event):
            self._handle_enter(event, llm_task)

        @app_keybindings.add("c-y")
        def _(event):
            ui.toggle_yolo()

        @app_keybindings.add("c-o")
        def _(event):
            ui.toggle_collapsible_block()

        @app_keybindings.add("c-x")
        def _(event):
            self._handle_delete_queued(event)

        @app_keybindings.add(
            "c-g",
            filter=no_active_choice & ~has_completions & ~has_selection,
        )
        def _(event):
            self._handle_send_queued_now(event)

        mode_key = "tab" if CFG.IS_TERMUX else "s-tab"

        @app_keybindings.add(mode_key, filter=no_active_choice & ~has_completions)
        def _(event):
            self._handle_cycle_mode(event)

    def _handle_choice_cursor(self, event: Any, delta: int) -> None:
        self._ui.selection_part.move_choice_cursor(delta)

    def _handle_choice_confirm(self, event: Any) -> None:
        self._ui.selection_part.confirm_choice()

    def _handle_choice_toggle(self, event: Any) -> None:
        self._ui.selection_part.toggle_choice_current()

    def _handle_page_output(self, event: "KeyPressEvent", direction: int) -> None:
        """PageUp/PageDown: move the transcript, not whichever pane has focus."""
        page_output(self._ui.output_field, event, direction, self._ui.output_follow)

    def _handle_jump_to_tail(self, event: "KeyPressEvent") -> None:
        """Ctrl+End: back to the newest output, following it again."""
        self._ui.output_follow.jump_to_tail(self._ui.output_field)

    def _handle_toggle_focus(self, event: Any) -> None:
        ui = self._ui
        if event.app.layout.has_focus(ui.input_field):
            event.app.layout.focus(ui.output_field)
        else:
            event.app.layout.focus(ui.input_field)

    def _handle_copy_or_clear(self, event: Any) -> None:
        """Ctrl+C / Esc,C — copy selection, clear the draft, or exit.

        The output buffer holds raw ANSI codes (e.g. muted tool-call
        detail); strip them so the clipboard gets plain text, including the
        sequence a selection can cut in half at either edge.
        """
        ui = self._ui
        focused = event.app.current_buffer
        selection = focused.selection_state
        if selection is not None:
            # Both read before `copy_selection()`: it drops the selection state.
            start = min(
                selection.original_cursor_position, focused.document.cursor_position
            )
            document_text = focused.document.text
            data = focused.copy_selection()
            data.text = remove_selection_style(document_text, start, data.text)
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

    def _handle_exit_if_empty(self, event: Any) -> None:
        """Ctrl+D — exit when the input draft is empty."""
        ui = self._ui
        if ui.input_field.buffer.text != "":
            return
        ui.cancel_pending_confirmations(flush=False)
        # `cancel_current_turn` cancels, announces and fires the Stop.
        if ui.is_turn_running:
            ui.cancel_current_turn("ctrl_d", flush=False)
        event.app.exit()

    def _handle_delete_queued(self, event: "KeyPressEvent") -> None:
        """Ctrl+X drops the queued message Up Arrow has recalled, if any.

        Only from the input field: with focus in the output pane a leftover
        recall must not be deleted out of sight.
        """
        ui = self._ui
        if not event.app.layout.has_focus(ui.input_field):
            return
        ui.handle_delete_queued(event)

    def _handle_send_queued_now(self, event: "KeyPressEvent") -> None:
        """Ctrl+G sends the queued messages into the running turn, now.

        The draft is left alone: Ctrl+G is not a submit, so a command in the
        draft is not run and the text the user typed is not lost.
        """
        ui = self._ui
        report = ui.send_queued_messages_now()
        ui.append_to_output(stylize_muted(f"\n  ⏩ {describe_delivery(report)}\n"))
        ui.invalidate_ui()

    def _handle_side_question_typed(self, event: "KeyPressEvent") -> None:
        """Send a character typed while the `/btw` panel has focus to the input."""
        self._ui.handle_side_question_typed_text(event.data)

    def _handle_escape(self, event: Any) -> None:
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

    def _handle_enter(self, event: Any, llm_task: "AnyTask") -> None:
        ui = self._ui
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

        if self._has_handled_multiline(event):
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

    def _handle_cycle_mode(self, event: Any) -> None:
        self._ui.cycle_mode()

    def _has_handled_multiline(self, event) -> bool:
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
            buff.reset()
            ui.reset_previous_recall()
            self._send_to_sub_agent(viewing_agent_id, text)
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

    def _send_to_sub_agent(self, agent_id: str, message: str) -> None:
        ui = self._ui
        session_id = get_session_ownership_key(ui.conversation_session_name)

        async def send() -> None:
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

        task = asyncio.create_task(send())
        ui.background_tasks.add(task)
        task.add_done_callback(ui.background_tasks.discard)
