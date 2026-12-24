"""Queued-message recall, editing and deletion for the default `UI`.

`UIMessageEditing` handles Up/Down/Enter/Ctrl+X. Previous-message recall is
delegated to `PreviousMessageHistory`, and the echo of a queued message in the
transcript is tracked by `UIMessageEcho`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from zrb.llm.presentation.ui.base.message_queue import QueuedMessage
from zrb.llm.presentation.ui.default.message_editing_echo import (
    RenderedEcho,
    UIMessageEcho,
)
from zrb.util.cli.style import stylize_warning

if TYPE_CHECKING:
    from prompt_toolkit.buffer import Buffer
    from prompt_toolkit.key_binding import KeyPressEvent

    from zrb.llm.presentation.ui.default.previous_message_history import (
        PreviousMessageHistory,
    )
    from zrb.llm.presentation.ui.default.ui import UI


class UIMessageEditing:
    """Up/Down/Enter editing of still-queued messages (part of the default `UI`)."""

    def __init__(self, ui: "UI") -> None:
        self._ui = ui
        self._queued_edit_entry: QueuedMessage | None = None
        self._queued_edit_draft: str = ""
        self._previous_recall_index: int | None = None
        self._previous_recall_draft: str = ""
        self._echo = UIMessageEcho(ui)

    async def edit_in_editor(self, event: "KeyPressEvent") -> None:
        """Hand the draft to the user's editor and put it back in the prompt.

        The draft is not sent: Enter still does that, so the editor is a place
        to write, not a second way to submit. An unchanged file leaves the
        prompt and its cursor exactly where they were.
        """
        # lazy: zrb internal (heavy via transitive) — edit_util reaches zrb.util.yaml
        from zrb.llm.capabilities.tool_call.edit_util import edit_text_via_editor

        buffer = event.current_buffer
        edited = await edit_text_via_editor(self._ui, buffer.text)
        if edited is None:
            return
        buffer.text = edited
        buffer.cursor_position = len(edited)

    @property
    def queued_edit_entry(self) -> QueuedMessage | None:
        """The still-queued message currently recalled for editing, if any."""
        return self._queued_edit_entry

    @queued_edit_entry.setter
    def queued_edit_entry(self, value: QueuedMessage | None) -> None:
        # The entry carries the flag, not this helper: a checkpoint delivers
        # from the turn's own thread, where this object is not in hand, and it
        # has to see that the message is being edited (ADR-0076).
        current = self._queued_edit_entry
        if current is not None and current is not value:
            current.is_being_edited = False
        self._queued_edit_entry = value
        if value is not None:
            value.is_being_edited = True

    @property
    def queued_edit_draft(self) -> str:
        """The in-progress input text saved when a recall started, if any."""
        return self._queued_edit_draft

    @queued_edit_draft.setter
    def queued_edit_draft(self, value: str) -> None:
        self._queued_edit_draft = value

    def reset_previous_recall(self) -> None:
        """Forget any in-progress previous-message recall (called after /load)."""
        self._previous_recall_index = None
        self._previous_recall_draft = ""

    def recall_navigation_active(self) -> bool:
        """Whether Up should walk recalled messages rather than move the cursor.

        True while the input still holds the untouched recalled text — a
        queued message or a previous message — with the cursor at its end,
        needed because a multi-line recall leaves the cursor off the first
        line, where Up would otherwise move the cursor.
        """
        if self._is_previous_recall_active():
            return True
        entry = self._queued_edit_entry
        if entry is None:
            return False
        buffer = self._ui.input_field.buffer
        return buffer.text == entry.text and buffer.cursor_position == len(buffer.text)

    def handle_up_arrow(self, event: KeyPressEvent) -> bool:
        """Recall a message into the input field for editing.

        Prefers a still-queued message; with none queued it walks the
        previous-message history (the loaded conversation, then the
        cross-session history) newest first. Returns ``True`` when the
        keypress was consumed; ``False`` lets the input field's history
        recall run.
        """
        buffer = event.current_buffer
        entry = self._queued_edit_entry
        if entry is not None:
            return self._has_recalled_older_queued(buffer, entry)
        if self._has_recalled_latest_queued(buffer, save_draft=True):
            return True
        return self._has_recalled_older_previous(buffer)

    def handle_down_arrow(self, event: KeyPressEvent) -> bool:
        """Step toward the newest queued message, then exit edit mode.

        Returns ``True`` when the keypress was consumed; ``False`` lets the
        input field's history recall run. With an empty input field and no
        recall navigation in progress, Down Arrow opens the sub-agent picker
        instead (consumed) when live sub-agent sessions exist.
        """
        buffer = event.current_buffer
        if (
            buffer.text.strip() == ""
            and not self.recall_navigation_active()
            and self._ui.open_agent_picker()
        ):
            return True
        entry = self._queued_edit_entry
        if entry is None:
            return self._has_recalled_newer_previous(buffer)
        return self._has_recalled_newer_queued(buffer, entry)

    def handle_enter_queued_edit(self, event: KeyPressEvent) -> bool:
        """Handle Enter after recalling a still-queued message.

        Replaces a still-queued message's text in place. An empty edit cancels
        back to the saved draft. If the recalled message's turn already started
        (so the queue no longer holds it), the first Enter explains that it is
        no longer waiting and is consumed; the next Enter follows the
        plain-submit path. An ordinary previous-message recall recalls no queued
        entry at all, so Enter submits it directly — no stale-queue warning.
        """
        entry = self._queued_edit_entry
        if entry is None:
            return False
        self.queued_edit_entry = None
        text = event.current_buffer.text
        if not text.strip():
            # An empty edit cancels and restores the pre-edit draft.
            self._load_edit_text(event.current_buffer, self._queued_edit_draft)
            return True
        if self._ui.edit_queued_message(entry, text):
            event.current_buffer.reset()
            return True
        self._warn_uneditable_recall()
        return True

    def handle_delete_queued(self, event: "KeyPressEvent") -> None:
        """Ctrl+X while a still-queued message is recalled: drop it from the
        queue, and take its echoed line out of every transcript.

        Nothing when no message is recalled, so the key is harmless to press.
        The input always goes back to the draft saved before the recall — also
        when the message's turn started while it was recalled, where abandoning
        the recall is all that is left and the recalled text must not be left in
        the buffer to be submitted again by a later Enter.
        """
        entry = self._queued_edit_entry
        if entry is None:
            return
        self.queued_edit_entry = None
        self._ui.delete_queued_message(entry)
        self._load_edit_text(event.current_buffer, self._queued_edit_draft)

    def track_rendered_echo(self, entry: QueuedMessage, header: str) -> None:
        """Record the span of an echo whose body was rendered as Markdown."""
        self._echo.track_rendered_echo(entry, header)

    def track_echo_span(self, entry: QueuedMessage, echo: str) -> None:
        """Record where `echo` landed so an edit can rewrite it in place."""
        self._echo.track_echo_span(entry, echo)

    def redraw_echo(self, entry: QueuedMessage) -> str | None:
        """Splice `entry`'s echo back into the output buffer at its current text."""
        return self._echo.redraw_echo(entry)

    def remove_echo(self, entry: QueuedMessage) -> None:
        """Take `entry`'s echoed line out of this UI's output buffer."""
        self._echo.remove_echo(entry)

    def render_echo(self, source: RenderedEcho, width: int | None) -> str:
        """Render a queued message's whole echo — header, body, separator."""
        return self._echo.render_echo(source, width)

    def _load_edit_text(self, buffer: Buffer, text: str) -> None:
        """Put `text` in the input buffer with the cursor at its end.

        `Buffer.text` keeps the cursor where it was, which would strand it
        mid-message when recalling a text longer than the draft it replaces.
        """
        buffer.text = text
        buffer.cursor_position = len(text)

    @property
    def _previous_history(self) -> "PreviousMessageHistory | None":
        """The previous-message history, or None when the owner has none."""
        return getattr(self._ui, "previous_messages", None)

    def _is_previous_recall_active(self) -> bool:
        """Whether the input still holds the untouched recalled previous message."""
        index = self._previous_recall_index
        if index is None:
            return False
        history = self._previous_history
        if history is None:
            return False
        strings = history.recall_strings()
        if index >= len(strings):
            return False
        buffer = self._ui.input_field.buffer
        recalled = strings[index]
        return buffer.text == recalled and buffer.cursor_position == len(buffer.text)

    def _has_recalled_older_queued(self, buffer: Buffer, entry: QueuedMessage) -> bool:
        if not self.recall_navigation_active():
            # The user edited since the recall; navigating would clobber the
            # edit, which the saved (pre-recall) draft cannot restore.
            return False
        queue = self._ui.effective_message_queue
        if not queue.contains(entry):
            # The recalled message's turn started: recall afresh, keeping the
            # saved pre-recall draft.
            self.queued_edit_entry = None
            return self._has_recalled_latest_queued(buffer)
        older = queue.editable_before(entry)
        if older is not None:
            self.queued_edit_entry = older
            self._load_edit_text(buffer, older.text)
        return True

    def _has_recalled_newer_queued(self, buffer: Buffer, entry: QueuedMessage) -> bool:
        # Same guard as Up: never restore the draft over an in-progress edit.
        if not self.recall_navigation_active():
            return False
        queue = self._ui.effective_message_queue
        if not queue.contains(entry):
            self.queued_edit_entry = None
            return False
        newer = queue.editable_after(entry)
        if newer is not None:
            self.queued_edit_entry = newer
            self._load_edit_text(buffer, newer.text)
            return True
        # Past the newest queued message: exit edit mode, restore the draft.
        self.queued_edit_entry = None
        self._load_edit_text(buffer, self._queued_edit_draft)
        return True

    def _has_recalled_older_previous(self, buffer: Buffer) -> bool:
        history = self._previous_history
        if history is None:
            return False
        strings = history.recall_strings()
        if not strings:
            return False
        if self._previous_recall_index is None:
            self._previous_recall_draft = buffer.text
            self._previous_recall_index = 0
            self._load_edit_text(buffer, strings[0])
            return True
        if not self._is_previous_recall_active():
            # The user edited the recalled message; fall through rather than
            # clobber the edit.
            return False
        if self._previous_recall_index >= len(strings) - 1:
            # Already at the oldest previous message: swallow the key so the
            # prompt-toolkit history does not re-walk the same entries.
            return True
        self._previous_recall_index += 1
        self._load_edit_text(buffer, strings[self._previous_recall_index])
        return True

    def _has_recalled_newer_previous(self, buffer: Buffer) -> bool:
        history = self._previous_history
        if history is None or self._previous_recall_index is None:
            return False
        if not self._is_previous_recall_active():
            # The user edited the recall; never restore the draft over it.
            return False
        if self._previous_recall_index > 0:
            self._previous_recall_index -= 1
            strings = history.recall_strings()
            self._load_edit_text(buffer, strings[self._previous_recall_index])
            return True
        # Past the newest previous message: exit recall, restore the draft.
        self._previous_recall_index = None
        self._load_edit_text(buffer, self._previous_recall_draft)
        return True

    def _has_recalled_latest_queued(
        self, buffer: Buffer, save_draft: bool = False
    ) -> bool:
        """Load the newest queued message into the input field.

        On the first recall (`save_draft=True`), save the in-progress text for
        Down; later stale-edit recalls leave the saved draft untouched.
        """
        newest = self._ui.effective_message_queue.latest_editable()
        if newest is None:
            return False
        if save_draft:
            self._queued_edit_draft = buffer.text
        self.queued_edit_entry = newest
        self._load_edit_text(buffer, newest.text)
        return True

    def _warn_uneditable_recall(self) -> None:
        """Explain why a recalled message needs a second Enter to submit."""
        self.queued_edit_entry = None
        self.reset_previous_recall()
        self._ui.append_to_output(
            stylize_warning(
                "\n  ❗ Message is no longer waiting (already started or sent); "
                "press Enter again to send it as a new message.\n"
            )
        )
